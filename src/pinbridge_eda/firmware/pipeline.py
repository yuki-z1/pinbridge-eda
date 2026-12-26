"""编排固件生成、校验和交付，提供命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import ExitStack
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
    _runtime_secrets,
    _unwrap_markdown_fence,
    build_bringup_source_prompt,
    build_engineering_report_prompt,
    enhance_with_verification_loop,
    sanitize_secrets_in_obj,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import (
    check_c_syntax,
    resolve_verification_level,
    verify_bringup_source_constraints,
    verify_generated_header,
    verify_hal_source,
)

from ._facade_deps import facade_function, resolve_facade_attr
from .renderers import (
    _layout_report,
    render_board_pins_h,
    render_bringup_test_c,
    render_markdown_report,
)
from .storage_and_gate import (
    FirmwareStorageError,
    _FirmwareStage,
    _guard_output_path,
    _guard_pcb_outputs,
    _write_output,
    _commit_files_transactional,
    prepend_llm_source_banner,
    translate_drc_violations,
    _classify_blocking_gate,
)
from .topology_plan import build_verification_breakdown, summarize_bringup_topology


def _generate_bringup_with_llm(
    analysis: dict[str, Any],
    stage: _FirmwareStage,
    header_text: str,
    llm_client_fn: Callable[[list[dict[str, str]]], dict[str, Any]],
    max_retries: int = 1,
) -> tuple[str, list[dict[str, Any]], bool]:
    """调用大模型生成 ANSI C 自检代码并执行真实 C 语法/编译检查与自修复，异常时回退确定性模板。"""
    rounds: list[dict[str, Any]] = []
    messages = facade_function(build_bringup_source_prompt)(analysis, header_text)
    fallback_text = facade_function(render_bringup_test_c)(analysis)
    last_code = ""

    for attempt_idx in range(1, max_retries + 2):
        try:
            resp = llm_client_fn(messages)
        except Exception as exc:  # noqa: BLE001
            # 自定义客户端的异常文本可能含有不在环境变量中的凭据。
            error = f"模型调用失败（{type(exc).__name__}）"
            rounds.append({"attempt": attempt_idx, "ok": False, "error": error, "fallback": True,
                           "errors": [error], "constraint_ok": False, "constraint_errors": []})
            stage.write(fallback_text)
            return fallback_text, rounds, True

        raw_content = str(resp.get("content") or "")
        code = facade_function(_extract_code_block)(raw_content)
        if not code.strip():
            rounds.append(
                {
                    "attempt": attempt_idx,
                    "model": resp.get("model"),
                    "latency_ms": resp.get("latency_ms"),
                    "ok": False,
                    "error": "模型未输出有效的 bringup_test.c 代码块",
                    "errors": ["模型未输出有效的 bringup_test.c 代码块"],
                    "constraint_ok": False,
                    "constraint_errors": [],
                    "fallback": attempt_idx > max_retries,
                }
            )
            if attempt_idx <= max_retries:
                messages = [
                    *messages,
                    {"role": "assistant", "content": raw_content},
                    {"role": "user", "content": "未检测到有效 C 代码块，请输出完整的 ```c 代码块（包含 #include \"board_pins.h\" 与 int main(void)）。"},
                ]
                continue
            stage.write(fallback_text)
            return fallback_text, rounds, True

        last_code = code
        header_file, source_file = stage.write(code)
        syn_res = facade_function(check_c_syntax)(header_file, source_file)
        constraint_res = facade_function(verify_bringup_source_constraints)(code, analysis, header_text=header_text)
        combined_errors = list(syn_res.get("errors") or []) + list(constraint_res.get("errors") or [])
        passed = bool(syn_res.get("ok") and constraint_res.get("ok"))
        rounds.append(
            {
                "attempt": attempt_idx,
                "model": resp.get("model"),
                "latency_ms": resp.get("latency_ms"),
                "ok": passed,
                "errors": combined_errors,
                "constraint_ok": constraint_res["ok"],
                "constraint_errors": constraint_res["errors"],
                "compiler": syn_res.get("compiler"),
            }
        )
        if passed:
            return code, rounds, False

        if attempt_idx <= max_retries:
            err_lines = "\n".join(f"- {e}" for e in combined_errors)
            messages = [
                *messages,
                {"role": "assistant", "content": raw_content},
                {
                    "role": "user",
                    "content": f"C 语法、编译或硬件约束检查未通过，请严格遵循 ANSI C/SDCC 规范修正以下报错并重新输出完整 ```c 代码块：\n{err_lines}",
                },
            ]

    # 若重试后仍存在错误，保留模型最后一次输出供排查（若为空则退回模板）
    if last_code.strip():
        return last_code, rounds, False
    stage.write(fallback_text)
    return fallback_text, rounds, True


def generate_firmware_bundle(
    project_path: str | Path,
    out_dir: str | Path,
    allow_warnings: bool = False,
    drc_items: list[Any] | None = None,
    llm_client_fn: Callable[[list[dict[str, str]]], dict[str, Any]] | None = None,
    max_llm_retries: int = 1,
    mcu_designator: str | None = None,
    llm_model_name: str | None = None,
    llm_full_suite: bool = False,
    llm_targets: list[str] | None = None,
    board: str | None = None,
    pcb_view_dir: str | Path | None = None,
    pin_overrides: dict[str, Any] | Callable[[str], dict[str, Any] | None] | None = None,
    hal_target: str = "generic",
) -> dict[str, Any]:
    """端到端分析 .eprj3 工程，执行分级安全门禁并写出 board_pins.h、bringup_test.c 与 report.md。"""
    hal_targets = resolve_facade_attr("SUPPORTED_HAL_TARGETS", SUPPORTED_HAL_TARGETS)
    hal_norm = (hal_target or "generic").strip().lower()
    if hal_norm not in hal_targets:
        raise ValueError(f"不支持的 HAL 目标: {hal_target}（仅支持 {', '.join(hal_targets)}）")
    analysis = facade_function(analyze_project)(project_path, mcu_designator=mcu_designator, board=board)
    override_summary: dict[str, Any] = {"applied_count": 0, "stale_count": 0, "excluded_count": 0, "stale_pins": []}
    resolved_overrides = (
        pin_overrides(str(analysis.get("project_root") or project_path))
        if callable(pin_overrides)
        else pin_overrides
    )
    if resolved_overrides:
        analysis, override_summary = facade_function(apply_pin_overrides_to_analysis)(analysis, resolved_overrides)
    out_path = Path(out_dir)
    try:
        _guard_output_path(out_path)
        if pcb_view_dir:
            _guard_pcb_outputs(Path(pcb_view_dir), 8)
        out_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise facade_function(FirmwareStorageError)("OUTPUT_DIR_UNWRITABLE", "mkdir", "output directory", exc) from exc

    drc_zh = facade_function(translate_drc_violations)(drc_items=drc_items, diagnostics=analysis.get("diagnostics"))
    layout_fields = {}
    view_files = {}
    if pcb_view_dir:
        check = facade_function(inspect_and_render_pcb_layout)(project_path, pcb_view_dir, board=board, model=llm_model_name)
        layout_fields["layout_check"] = check
        analysis.update(layout_fields)
        drc_zh.extend(facade_function(translate_drc_violations)(diagnostics=check))
        if check["overview_svg"]:
            view_files["pcb_overview"] = check["overview_svg"]
    block_category, blocking, guidance_zh = facade_function(_classify_blocking_gate)(analysis)

    if blocking and not (allow_warnings and block_category == "PARSE_SANITY_WARNING"):
        report_file = out_path / "report.md"
        report_text = facade_function(render_markdown_report)(
            analysis,
            drc_zh,
            blocking_reasons=blocking,
            block_category=block_category,
        )
        facade_function(_write_output)(report_file, report_text)
        return {
            "ok": False,
            "blocked": True,
            "firmware_skipped": block_category == "NO_MCU_FOUND",
            "block_category": block_category,
            "blocking_reasons": blocking,
            "guidance_zh": guidance_zh,
            "pcb_skipped": bool(analysis.get("pcb_skipped")),
            "power_on_review": analysis.get("power_on_review"),
            "analysis": analysis,
            "files": {"report": str(report_file), **view_files},
            **layout_fields,
        }

    header_file = out_path / "board_pins.h"
    source_file = out_path / "bringup_test.c"
    report_file = out_path / "report.md"
    targets = [header_file, source_file, report_file]
    if llm_client_fn is not None:
        targets.append(out_path / "llm_trace.json")
    if hal_norm != "generic":
        targets.append(out_path / "pinbridge_hal.h")
        hal_names = ["generic.c", f"{hal_norm}_hal.c"]
        if hal_norm in {"stm32", "ch32"}:
            hal_names.append(f"Makefile.{hal_norm}.example")
        elif hal_norm == "esp32":
            hal_names.append("CMakeLists.txt.esp32.example")
        targets.extend(out_path / "hal" / (name + suffix) for name in hal_names for suffix in ("", ".new"))
    for target in targets:
        try:
            _guard_output_path(target)
        except OSError as exc:
            raise facade_function(FirmwareStorageError)("OUTPUT_WRITE_FAILED", "write", target.name, exc) from exc
    bringup_summary = facade_function(summarize_bringup_topology)(analysis)

    ordered_targets: list[str] = []
    if llm_client_fn is not None:
        valid_order = ("pins", "bringup", "report")
        if llm_targets is not None:
            raw_set = {str(x).strip() for x in llm_targets if str(x).strip()}
            ordered_targets = [t for t in valid_order if t in raw_set]
            if not ordered_targets:
                raise ValueError("请至少选择 1 个要由模型生成的基础文件")
        else:
            ordered_targets = ["pins", "bringup", "report"] if llm_full_suite else ["pins"]
    target_set = set(ordered_targets)

    llm_summary: dict[str, Any] | None = None
    extra_files: dict[str, str] = {}
    trace_payload: dict[str, Any] | None = None
    generated_files: list[str] = []

    if llm_client_fn is not None:
        trace_payload = {
            "project_name": analysis.get("project_name"),
            "mcu_designator": (analysis.get("mcu") or {}).get("designator"),
            "targets": ordered_targets,
        }
        llm_summary = {
            "used": True,
            "full_suite": len(ordered_targets) == 3,
            "targets": ordered_targets,
            "generated_files": generated_files,
            "ok": True,
            "header_ok": True,
            "model": llm_model_name or "",
            "attempts_used": 0,
            "repaired_on_retry": False,
        }

    if llm_client_fn is not None and "pins" in target_set:
        llm_res = facade_function(enhance_with_verification_loop)(analysis, llm_client_fn, max_retries=max_llm_retries)
        raw_header_code = str(llm_res.get("header_code") or "").strip()
        if raw_header_code:
            header_text = facade_function(prepend_llm_source_banner)(
                raw_header_code,
                llm_model_name or "configured-llm",
                is_markdown=False,
            )
            generated_files.append("pins")
        else:
            header_text = "/* 模型未输出有效的头文件代码块，请查看 verify_trace.log 排查原因。 */\n"
        res_trace = dict(llm_res.get("trace") or {})
        if trace_payload is not None:
            trace_payload.update(res_trace)
        if llm_summary is not None:
            llm_summary["header_ok"] = bool(llm_res.get("ok"))
            llm_summary["attempts_used"] = llm_res.get("attempts_used", 0)
            llm_summary["repaired_on_retry"] = bool(res_trace.get("repaired_on_retry"))
    else:
        header_text = facade_function(render_board_pins_h)(analysis)

    committed_code_files: dict[str, str] = {}
    preserved_user_hal_files: list[str] = []
    use_hal_hdr = hal_norm != "generic"
    hal_header_text = ""
    hal_source_text = ""
    hal_verification: dict[str, Any] | None = None
    if use_hal_hdr:
        hal_header_text = facade_function(render_pinbridge_hal_h)(analysis)
        if hal_norm == "stm32":
            hal_source_text = facade_function(render_stm32_hal_c)(analysis)
        elif hal_norm == "stc51":
            hal_source_text = facade_function(render_stc51_hal_c)(analysis)
        elif hal_norm == "esp32":
            hal_source_text = facade_function(render_esp32_hal_c)(analysis)
        elif hal_norm == "ch32":
            hal_source_text = facade_function(render_ch32_hal_c)(analysis)
    with ExitStack() as stack:
        stage = facade_function(_FirmwareStage)(stack, out_path, header_text)
        stage.write()
        if use_hal_hdr and stage.directory is not None:
            (stage.directory / "pinbridge_hal.h").write_text(hal_header_text, encoding="utf-8")
        verify_res = facade_function(verify_generated_header)(header_text, analysis.get("mcu"))

        if llm_client_fn is not None and "pins" in target_set and not verify_res.get("ok"):
            syntax_res = {
                "ok": False,
                "verification_level": "failed",
                "compiler": None,
                "compiler_checked": False,
                "compiler_output": "",
                "errors": ["头文件网表一致性校验未通过，已停止下游 C 代码生成并保护已有正式产物"],
            }
            if llm_summary is not None and "bringup" in target_set:
                llm_summary["source_ok"] = False
                llm_summary["source_fallback"] = False
                llm_summary["source_skipped"] = True
        else:
            source_fb = False
            use_llm_source = llm_client_fn is not None and "bringup" in target_set
            if use_llm_source:
                source_text, source_rounds, source_fb = facade_function(_generate_bringup_with_llm)(
                    analysis, stage, header_text, llm_client_fn, max_retries=max_llm_retries,
                )
                if not source_fb:
                    source_text = facade_function(prepend_llm_source_banner)(
                        source_text, llm_model_name or "configured-llm", is_markdown=False,
                    )
                    generated_files.append("bringup")
                if trace_payload is not None:
                    trace_payload["source_rounds"] = source_rounds
            else:
                source_text = facade_function(render_bringup_test_c)(analysis, use_hal_header=use_hal_hdr)
            stage_header, stage_source = stage.write(source_text)
            syntax_res = facade_function(check_c_syntax)(stage_header, stage_source)
            constraint_res = facade_function(verify_bringup_source_constraints)(source_text, analysis, header_text=header_text)
            syntax_res["constraint_check"] = constraint_res
            if not constraint_res["ok"]:
                syntax_res["errors"] = list(syntax_res.get("errors") or []) + constraint_res["errors"]
                syntax_res["ok"] = False
                syntax_res["verification_level"] = "failed"
            if use_hal_hdr:
                hal_verification = facade_function(verify_hal_source)(
                    hal_source_text,
                    hal_norm,
                    analysis,
                    header_text=header_text,
                    hal_header_text=hal_header_text,
                    out_dir=stage.directory,
                )
                syntax_res["hal_verification"] = hal_verification
                if not hal_verification["ok"]:
                    syntax_res["errors"] = list(syntax_res.get("errors") or []) + hal_verification["errors"]
                    syntax_res["ok"] = False
                    syntax_res["verification_level"] = "failed"
            if use_llm_source and llm_summary is not None:
                llm_summary["source_ok"] = bool(syntax_res.get("ok")) and not source_fb
                llm_summary["source_fallback"] = source_fb

        verification_level = facade_function(resolve_verification_level)(verify_res, syntax_res)
        verification_breakdown = facade_function(build_verification_breakdown)(
            analysis,
            verify_res=verify_res,
            syntax_res=syntax_res,
            bringup_summary=bringup_summary,
            hal_target=hal_norm,
            override_summary=override_summary,
        )
        if hal_verification is not None and hal_norm == "stc51" and hal_verification.get("compiler_checked"):
            verification_breakdown["target_sdk_build"]["toolchain"] = hal_verification.get("compiler")
            verification_breakdown["target_sdk_build"]["display"] = (
                "已生成 hal/stc51_hal.c 并通过宿主 sdcc -c 编译（非实物烧录/实板测试）"
            )
        preserved_previous_files: list[str] = []
        if verify_res.get("ok") and syntax_res.get("ok"):
            facade_function(_commit_files_transactional)(header_file, header_text, source_file, source_text)
            committed_code_files["header"] = str(header_file)
            committed_code_files["source"] = str(source_file)
            if use_hal_hdr:
                write_hal = facade_function(write_hal_file_protected)
                hal_h_file = out_path / "pinbridge_hal.h"
                facade_function(_write_output)(hal_h_file, hal_header_text)
                committed_code_files["hal_header"] = str(hal_h_file)

                hal_dir = out_path / "hal"
                hal_results = []
                generic_res = write_hal(hal_dir / "generic.c", facade_function(render_generic_hal_c)(analysis))
                committed_code_files["hal_generic"] = generic_res["path"]
                hal_results.append(generic_res)

                if hal_norm == "stm32":
                    stm32_res = write_hal(hal_dir / "stm32_hal.c", hal_source_text)
                    mk_res = write_hal(
                        hal_dir / "Makefile.stm32.example",
                        facade_function(render_stm32_makefile_example)(analysis),
                        comment_style="make",
                    )
                    committed_code_files["hal_stm32"] = stm32_res["path"]
                    committed_code_files["hal_makefile"] = mk_res["path"]
                    hal_results.extend([stm32_res, mk_res])
                elif hal_norm == "stc51":
                    stc_res = write_hal(hal_dir / "stc51_hal.c", hal_source_text)
                    committed_code_files["hal_stc51"] = stc_res["path"]
                    hal_results.append(stc_res)
                elif hal_norm == "esp32":
                    esp_res = write_hal(hal_dir / "esp32_hal.c", hal_source_text)
                    cmake_res = write_hal(
                        hal_dir / "CMakeLists.txt.esp32.example",
                        facade_function(render_esp32_cmake_example)(analysis),
                        comment_style="make",
                    )
                    committed_code_files["hal_esp32"] = esp_res["path"]
                    committed_code_files["hal_esp32_cmake"] = cmake_res["path"]
                    hal_results.extend([esp_res, cmake_res])
                elif hal_norm == "ch32":
                    ch32_res = write_hal(hal_dir / "ch32_hal.c", hal_source_text)
                    committed_code_files["hal_ch32"] = ch32_res["path"]
                    ch32_mk_res = write_hal(
                        hal_dir / "Makefile.ch32.example",
                        facade_function(render_ch32_makefile_example)(analysis),
                        comment_style="make",
                    )
                    committed_code_files["hal_ch32_makefile"] = ch32_mk_res["path"]
                    hal_results.extend([ch32_res, ch32_mk_res])

                for hr in hal_results:
                    if hr["preserved_user_file"]:
                        preserved_user_hal_files.append(Path(hr["written_path"]).name)
        else:
            for prev_file in (header_file, source_file):
                if prev_file.is_file():
                    preserved_previous_files.append(prev_file.name)

    if llm_client_fn is not None and "report" in target_set:
        report_rounds: list[dict[str, Any]] = []
        report_fb = False
        try:
            rep_resp = llm_client_fn(
                facade_function(build_engineering_report_prompt)(
                    analysis,
                    drc_zh,
                    verify_res,
                    syntax_res,
                    model_name=llm_model_name or "",
                )
            )
            rep_text = facade_function(_unwrap_markdown_fence)(str(rep_resp.get("content") or ""))
            if not rep_text.strip():
                raise facade_function(LlmClientError)("模型返回的诊断报告为空")
            resolved_rep_model = str(rep_resp.get("model") or llm_model_name or "configured-llm")
            report_text = facade_function(prepend_llm_source_banner)(rep_text, resolved_rep_model, is_markdown=True)
            report_text += facade_function(_layout_report)(analysis)
            generated_files.append("report")
            report_rounds.append(
                {
                    "attempt": 1,
                    "model": rep_resp.get("model"),
                    "latency_ms": rep_resp.get("latency_ms"),
                    "ok": True,
                }
            )
        except Exception as exc:  # noqa: BLE001
            report_fb = True
            report_text = facade_function(render_markdown_report)(
                analysis,
                drc_zh,
                verify_res=verify_res,
                syntax_res=syntax_res,
                llm_meta=llm_summary,
                preserved_previous_files=preserved_previous_files,
                verification_breakdown=verification_breakdown,
            )
            report_rounds.append({"attempt": 1, "ok": False, "error": f"模型调用失败（{type(exc).__name__}）",
                                  "fallback": True})

        if trace_payload is not None:
            trace_payload["report_rounds"] = report_rounds
        if llm_summary is not None:
            llm_summary["report_ok"] = not report_fb
            llm_summary["report_fallback"] = report_fb
    else:
        report_text = facade_function(render_markdown_report)(
            analysis,
            drc_zh,
            verify_res=verify_res,
            syntax_res=syntax_res,
            llm_meta=llm_summary,
            preserved_previous_files=preserved_previous_files,
            verification_breakdown=verification_breakdown,
        )

    if llm_summary is not None:
        ok_flags: list[bool] = []
        if "pins" in target_set:
            ok_flags.append(bool(llm_summary.get("header_ok")))
        if "bringup" in target_set:
            ok_flags.append(bool(llm_summary.get("source_ok")))
        if "report" in target_set:
            ok_flags.append(bool(llm_summary.get("report_ok")))
        llm_summary["ok"] = all(ok_flags) if ok_flags else True
        llm_summary["generated_files"] = list(generated_files)

    if trace_payload is not None:
        trace_file = out_path / "llm_trace.json"
        sanitized_trace = facade_function(sanitize_secrets_in_obj)(trace_payload, _runtime_secrets())
        facade_function(_write_output)(trace_file, json.dumps(sanitized_trace, ensure_ascii=False, indent=2))
        extra_files["llm_trace"] = str(trace_file)

    if preserved_previous_files and "历史产物防误用提醒" not in report_text:
        report_text = (
            report_text.rstrip()
            + "\n\n> **⚠️ 历史产物防误用提醒**：本次生成/校验未通过，输出目录中保留的已有文件（`"
            + ", ".join(preserved_previous_files)
            + "`）属于上一次成功生成，请勿误当作本次结果编译或烧录。\n"
        )

    facade_function(_write_output)(report_file, report_text)

    llm_ok = True if llm_summary is None else llm_summary["ok"]
    guidance_zh = ""
    if preserved_previous_files:
        guidance_zh = (
            f"本次生成/校验未通过，输出目录中保留的已有文件（{', '.join(preserved_previous_files)}）"
            "属于上一次成功生成，请勿误当作本次结果编译或烧录。"
        )
    bundle: dict[str, Any] = {
        "ok": bool(verify_res["ok"] and syntax_res["ok"] and llm_ok),
        "blocked": False,
        "firmware_skipped": False,
        "block_category": None,
        "blocking_reasons": [],
        "guidance_zh": guidance_zh,
        "preserved_previous_files": preserved_previous_files,
        "preserved_user_hal_files": preserved_user_hal_files,
        "hal_target": hal_norm,
        "pcb_skipped": bool(analysis.get("pcb_skipped")),
        "verification_level": verification_level,
        "power_on_review": analysis.get("power_on_review"),
        "bringup_summary": bringup_summary,
        "verification": verify_res,
        "syntax_check": syntax_res,
        "verification_breakdown": verification_breakdown,
        "l4_constraints": verification_breakdown.get("hardware_constraints"),
        "pin_overrides_summary": override_summary,
        "analysis": analysis,
        "files": {
            **committed_code_files,
            "report": str(report_file),
            **extra_files,
            **view_files,
        },
        **layout_fields,
    }
    if llm_summary is not None:
        bundle["llm"] = llm_summary
    return bundle


def main(argv: list[str] | None = None) -> int:
    """命令行入口：生成固件桥接产物包并输出校验摘要 JSON。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="生成 board_pins.h、bringup_test.c 并执行引脚网表与语法核验")
    parser.add_argument("project_dir", help=".eprj3 工程目录或索引文件")
    parser.add_argument("--out", required=True, help="产物输出目录")
    parser.add_argument("--mcu", help="手动指定主控芯片位号（如 U1）")
    parser.add_argument("--allow-warnings", action="store_true", help="仅人工放行 MCU_UNCONNECTED_SUSPECT 解析疑虑")
    hal_targets = resolve_facade_attr("SUPPORTED_HAL_TARGETS", SUPPORTED_HAL_TARGETS)
    parser.add_argument("--hal", choices=hal_targets, default="generic", help="HAL 适配层输出目标（默认 generic）")
    args = parser.parse_args(argv)

    result = facade_function(generate_firmware_bundle)(
        args.project_dir,
        args.out,
        allow_warnings=args.allow_warnings,
        mcu_designator=args.mcu,
        hal_target=args.hal,
    )
    compact = {k: v for k, v in result.items() if k != "analysis"}
    compact["project_name"] = result["analysis"].get("project_name")
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1
