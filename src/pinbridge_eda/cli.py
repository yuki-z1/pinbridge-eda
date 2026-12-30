"""PinBridge-EDA 统一命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from pinbridge_eda import cli_probe
from pinbridge_eda.cli_probe import probe_environment
from pinbridge_eda.diff_engine import diff_projects, render_diff_markdown, write_diff_bundle
from pinbridge_eda.eda_bridge import (
    LcedaBridgeError,
    close_session,
    ensure_schematic_open,
    fetch_netlist_and_drc,
    find_matching_session,
    highlight_targets,
    list_sessions,
    open_project,
)
from pinbridge_eda.eprj3_parser import MultiProjectParentError
from pinbridge_eda.epro2_loader import Epro2FormatError
from pinbridge_eda.firmware_gen import generate_firmware_bundle, translate_drc_violations
from pinbridge_eda.l4_pin_constraints import build_l4_summary, evaluate_l4_pin_constraints
from pinbridge_eda.llm_client import (
    LlmClientError,
    PROVIDER_PRESETS,
    build_compact_topology_prompt,
    check_benchmark_eligibility,
    enhance_with_verification_loop,
    is_subscription_endpoint,
    make_openai_client,
)
from pinbridge_eda.hal_adapters import SUPPORTED_HAL_TARGETS
from pinbridge_eda.pcb_deep_rules import (DEFAULT_CLEARANCE_MIL, DEFAULT_MIN_POWER_MIL,
    validate_clearance_mil, validate_min_power_mil, validate_min_signal_mil)
from pinbridge_eda.pin_overrides import normalize_project_key
from pinbridge_eda.check_status import analysis_checks, summary_zh, verification_checks
from pinbridge_eda.repair_brief import build_repair_brief
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import (
    check_c_syntax,
    resolve_verification_level,
    verify_generated_header,
    verify_hal_source,
    infer_compile_target,
    run_target_cross_compile,
)
from pinbridge_eda.web.storage import load_pin_overrides


def _split_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _resolve_project_arg(args: argparse.Namespace) -> str:
    proj_path = getattr(args, "project_opt", None) or getattr(args, "project_dir", None)
    if not proj_path:
        raise ValueError("请指定工程目录、.eprj3 索引文件或 .epro2 工程压缩包路径（可直接传位置参数或使用 --project）")
    return str(proj_path)


def _resolve_active_session(explicit_session: str | None = None, project_path: str | Path | None = None) -> str:
    if explicit_session:
        return explicit_session
    sessions = list_sessions()
    session = find_matching_session(sessions, project_path)
    if session:
        return str(session["sessionId"])
    if project_path is not None:
        raise LcedaBridgeError(
            "未找到与目标工程匹配的活跃会话，请先在客户端打开目标工程或显式传入 --session <id>。"
        )
    raise LcedaBridgeError("未发现可用的 lceda-pro 活跃会话，请先打开工程或传入 --session / --project")


_MCP_FRAMING_OPTIONS = ("auto", "ndjson", "content-length")


def collect_doctor_report() -> dict[str, Any]:
    """只读取解释器信息和可执行文件路径，不执行任何外部命令。"""
    version = sys.version_info[:3]
    python_ok = version >= (3, 10)
    core: dict[str, Any] = {
        "ok": True,
        "third_party_dependencies": [],
        "offline_ready": True,
        "note": "离线核心就绪，零第三方依赖。缺少可选工具不影响离线体检。",
    }
    toolchains = {}
    for name in ("sdcc", "arm-none-eabi-gcc", "riscv-none-elf-gcc", "node", "gcc", "clang"):
        path = shutil.which(name)
        toolchains[name] = {"available": path is not None, "path": path}
    client = cli_probe.find_lceda_cli()
    return {
        "ok": python_ok and core["offline_ready"],
        "offline_ready": core["offline_ready"],
        "python": {
            "version": ".".join(map(str, version)),
            "version_info": list(version),
            "ok": python_ok,
            "executable_name": Path(sys.executable).name,
        },
        "core_zero_dependencies": core,
        "toolchains": toolchains,
        "lceda_pro": {
            "found": client is not None,
            "path": str(client) if client is not None else None,
            "probed_live": False,
            "note": "仅做静态路径检查，未拉起客户端进程，避免弹窗。",
        },
        "mcp_stdio": {
            "command": "python -m pinbridge_eda mcp",
            "framing_options": list(_MCP_FRAMING_OPTIONS),
            "tools_count": 6,
            "prompts_count": 3,
        },
        "engineering_boundary": (
            "离线体检与草稿生成 ≠ 硬件安全上电放行。未联网核验原厂数据手册，待人工确认。"
            "打样与通电前须完成原生 DRC 与人工签核。"
        ),
    }


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = collect_doctor_report()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        py = report["python"]
        client = report["lceda_pro"]
        mcp = report["mcp_stdio"]
        print(f"离线体检 {'通过' if report['ok'] else '未通过'}")
        print(f"Python {py['version']} ({py['executable_name']}) {'符合要求' if py['ok'] else '需要 3.10 或更高版本'}")
        print(report["core_zero_dependencies"]["note"])
        for name, tool in report["toolchains"].items():
            print(f"  {name}  {tool['path'] or '未找到'}")
        print(f"lceda-pro  {client['path'] or '未找到'}  {client['note']}")
        print(f"启动 stdio MCP  {mcp['command']}")
        print(f"帧格式 {', '.join(mcp['framing_options'])}，{mcp['tools_count']} 个工具，{mcp['prompts_count']} 个 Prompt")
        print(report["engineering_boundary"])
    return 0 if report["ok"] else 1


def _cmd_probe(args: argparse.Namespace) -> int:
    report = probe_environment()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"CLI 探测状态: {'OK' if report.get('ok') else 'FAIL'}")
        print(f"CLI 路径: {report.get('cli_path') or '未找到'}")
        if report.get("version_header"):
            print(f"编辑器版本: {report['version_header']}")
        doctor_val = (report.get("doctor") or {}).get("value") or {}
        if isinstance(doctor_val, dict) and doctor_val:
            print(f"桥接连通: {doctor_val.get('connected')} (endpoint={doctor_val.get('endpoint')})")
        cc = report.get("c_compiler") or {}
        if cc.get("available"):
            print(f"C 编译器: {cc.get('compiler')} ({cc.get('path')})")
        else:
            print("C 编译器: 未检测到（支持离线静态语法校验）")
        if report.get("offline_ready"):
            print("离线核心能力: 就绪（offline_ready=True，缺可选组件仍可运行离线 analyze/generate/verify/diff）")
    return 0 if report.get("ok") else 1


def _format_compact_peer(peer: dict[str, Any]) -> str:
    """将对端引脚对象压缩为无损单行标签（保留位号、器件名、引脚号与引脚名）。"""
    des = str(peer.get("designator") or "").strip()
    name = str(peer.get("name") or "").strip()
    pnum = str(peer.get("pin_num") or "").strip()
    pname = str(peer.get("pin_name") or "").strip()
    comp_tag = f"{des}({name})" if name and name.upper() != des.upper() else des
    if pname and pname != pnum:
        return f"{comp_tag}.{pnum}:{pname}"
    return f"{comp_tag}.{pnum}"


def _compact_analyze_payload(payload: dict[str, Any], keep_review: bool = False) -> dict[str, Any]:
    """深度压缩 analyze --compact / --review 输出体积，同时保留信号连接、极性与通电审查状态。"""
    from .evidence import compact_fingerprint
    from .eprj3_parser import compact_parse_coverage
    payload = payload.copy()
    if "evidence_fingerprint" in payload:
        payload["evidence_fingerprint"] = compact_fingerprint(payload["evidence_fingerprint"])
    if "parse_coverage" in payload:
        payload["parse_coverage"] = compact_parse_coverage(payload["parse_coverage"])
    if "components" in payload and "topology_summary" not in payload:
        # Session snapshots receive a full analysis here. Preserve the evidence
        # before dropping component lists and shortening MCU peer records.
        from .convergence import _topology_summary
        payload["topology_summary"] = _topology_summary(payload)
    payload["compact"] = True
    if keep_review:
        payload["review_mode"] = True
        drop_keys = ("layout_preview", "components", "wires", "bounds")
    else:
        drop_keys = ("layout_preview", "components", "key_components", "power_summary", "wires", "bounds")
    for full_key in drop_keys:
        payload.pop(full_key, None)

    health = payload.get("project_health") or {}
    if health.get("status") == "ok":
        payload.pop("file_checklist", None)

    pcb_cons = payload.get("pcb_consistency")
    if isinstance(pcb_cons, dict):
        compact_pcb_cons: dict[str, Any] = {
            "checked": bool(pcb_cons.get("checked")),
            "ok": bool(pcb_cons.get("ok", True)),
            "summary_zh": pcb_cons.get("summary_zh") or "",
        }
        if pcb_cons.get("checked"):
            for k in (
                "schematic_components",
                "pcb_electrical_components",
                "pcb_non_electrical_components",
                "checked_pins",
                "matched_pins",
                "mismatch_count",
            ):
                if k in pcb_cons:
                    compact_pcb_cons[k] = pcb_cons[k]
            if not pcb_cons.get("ok"):
                compact_pcb_cons["only_in_schematic"] = (pcb_cons.get("only_in_schematic") or [])[:10]
                compact_pcb_cons["only_in_pcb"] = (pcb_cons.get("only_in_pcb") or [])[:10]
                compact_pcb_cons["mismatches"] = (pcb_cons.get("mismatches") or [])[:10]
        payload["pcb_consistency"] = compact_pcb_cons

    mcu_obj = payload.get("mcu")
    if isinstance(mcu_obj, dict) and isinstance(mcu_obj.get("pins"), list):
        mcu_obj = payload["mcu"] = mcu_obj.copy()
        unconnected_pins: list[str] = []
        compact_pins: list[dict[str, Any]] = []
        for p in mcu_obj["pins"]:
            role = p.get("role")
            if role == "UNCONNECTED":
                unconnected_pins.append(f"{p.get('pin_num')}:{p.get('pin_name')}")
                continue
            if role == "POWER":
                compact_pins.append(
                    {
                        "pin_num": p.get("pin_num"),
                        "pin_name": p.get("pin_name"),
                        "net": p.get("net"),
                        "role": role,
                        "software_gpio": bool(p.get("software_gpio", False)),
                    }
                )
                continue
            item: dict[str, Any] = {
                "pin_num": p.get("pin_num"),
                "pin_name": p.get("pin_name"),
                "net": p.get("net"),
                "role": role,
                "software_gpio": bool(p.get("software_gpio", True)),
            }
            peers_list = p.get("peers") or []
            if peers_list:
                item["peers"] = [_format_compact_peer(peer) for peer in peers_list]
            if p.get("polarity_summary"):
                item["polarity_summary"] = p["polarity_summary"]
            if p.get("drive_hints"):
                item["drive_hints"] = p["drive_hints"]
            compact_pins.append(item)

        mcu_obj["pins"] = compact_pins
        mcu_obj["unconnected_pins"] = unconnected_pins
        mcu_obj["unconnected_pin_count"] = len(unconnected_pins)

        cands = payload.get("mcu_candidates")
        if isinstance(cands, list):
            payload["mcu_candidates"] = [
                f"{c.get('designator')}:{c.get('name')}({c.get('connected_pins')}/{c.get('total_pins')})"
                for c in cands[:3]
                if isinstance(c, dict)
            ]

    return payload


def _print_layout(result: dict[str, Any]) -> None:
    if result["pcb_skipped"]:
        print("无有效 PCB，已跳过图面检查。")
        return
    counts = result["issue_counts"]
    print(f"坐标初筛发现疑似重叠 {counts['overlap']} 项，丝印压盘 {counts['silkscreen_on_pad']} 项，丝印互叠 {counts.get('silkscreen_overlap', 0)} 项")
    deep = result.get("deep_check") or {}
    if deep.get("enabled") and deep["counts"]["total"]:
        print(("深度体检 {total} 项，异网间距 {clearance_risk}、板边 {edge_clearance}、"
               "电源线宽 {power_trace_thin}、去耦距离 {decoupling_too_far}、晶振距离 {crystal_too_far}、"
               "断路飞线 {unrouted_net}、钻孔焊环 {drill_ring_risk}、NPTH 孔边侵铜 {npth_copper_intrusion}")
              .format(**deep["counts"]))
        if deep["counts"].get("signal_trace_thin"):
            print(f"信号线宽 {deep['counts']['signal_trace_thin']}")
    print(f"总览 {result['overview_svg']}")
    for crop in result["crops"]:
        print(f"#{crop['index']} {crop['summary']}  {crop['path']}")
    review = result["visual_review"]
    if result.get("visual_review_executed") is not True:
        print(review["multimodal_notice_zh"] if review.get("supports_vision") is True else review["notice_zh"])


def _cmd_pcb_view(args: argparse.Namespace) -> int:
    from .pcb_layout import inspect_and_render_pcb_layout

    rules = dict(clearance_mil=validate_clearance_mil(args.clearance_mil),
                 min_power_mil=validate_min_power_mil(args.min_power_mil),
                 min_signal_mil=validate_min_signal_mil(args.min_signal_mil))
    result = inspect_and_render_pcb_layout(
        _resolve_project_arg(args), args.out_dir, board=args.board, max_crops=args.max_crops,
        provider_id=args.provider, model=args.model, **rules,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_layout(result)
    return 0


def _print_sch_view(result: dict[str, Any]) -> None:
    print(f"原理图 {result['sheet_count']} 页，图面疑点 {result['total_issue_count']} 项")
    for sheet in result["sheets"]:
        print(f"P{sheet['page_number']} {sheet['title']}  {sheet['overview_svg']}")
    for crop in result["crops"]:
        print(f"#{crop['index']} {crop['summary']}  {crop['path']}")
    print(result["visual_review"]["notice_zh"])


def _cmd_sch_view(args: argparse.Namespace) -> int:
    from .sch_render import inspect_and_render_schematic

    result = inspect_and_render_schematic(
        _resolve_project_arg(args), args.out, board=args.board, max_crops=args.max_crops,
        provider_id=args.provider, model=args.model,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_sch_view(result)
    return 0


def _cmd_convergence(args: argparse.Namespace) -> int:
    from .convergence import analyze_convergence, write_convergence_artifacts

    report = analyze_convergence(args.snapshots, labels=args.label, requirements=args.requirements, min_power_mil=args.min_power_mil,
                                 min_signal_mil=args.min_signal_mil, clearance_mil=args.clearance_mil)
    if args.out:
        root = Path(args.out).resolve()
        for source in map(Path, args.snapshots):
            if source.is_dir() and root.is_relative_to(source.resolve()):
                raise PermissionError("请将报告输出到原工程目录外")
            if source.resolve() == (root / "convergence.json").resolve():
                raise PermissionError("请勿覆盖输入快照")
        written = write_convergence_artifacts(report, args.out)
        report["written_files"] = written["files"]
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else report["markdown"])
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    from .html_report import write_html_report

    if not Path(args.project).exists():
        raise ValueError("指定工程不存在")
    if Path(args.out).suffix.lower() != ".html":
        raise ValueError("请指定 .html 输出文件")
    result = write_html_report(args.project, args.out, board=args.board, mcu_designator=args.mcu,
                               min_power_mil=args.min_power_mil, min_signal_mil=args.min_signal_mil,
                               clearance_mil=args.clearance_mil)
    if args.json:
        fields = ("ok", "out_file_name", "bytes", "sha256", "project_name", "has_pcb",
                  "sheet_count", "p0_count", "p1_count", "status", "visual_review_executed",
                  "check_statuses", "all_requested_checks_passed")
        print(json.dumps({k: result[k] for k in fields}, ensure_ascii=False, indent=2))
    else:
        print(f"已导出 {result['out_file_name']} · P0 {result['p0_count']} 项 · P1 {result['p1_count']} 项"
              " · 仅供人工复核，不代表通电放行。")
    return 0


def _cmd_review_pack(args: argparse.Namespace) -> int:
    from pinbridge_eda.review_pack import export_review_pack

    result = export_review_pack(
        _resolve_project_arg(args), args.out, board=args.board, mcu_designator=args.mcu,
        clearance_mil=args.clearance_mil,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    summary = result["summary"]
    paths = [item["path"] for item in result["files"]] + ["manifest.json"]
    sch = sum(path.startswith("sch/") for path in paths)
    pcb = sum(path.startswith("pcb/") for path in paths)
    print(f"审板包 {result['project_name']} · P0 {summary['p0_count']} 项 · P1 {summary['p1_count']} 项")
    print(f"原理图 {result['sheet_count']} 页，共 {sch} 张图 · "
          f"主控引脚预览 {int(result['pinout_preview_available'])} 张 · "
          + (f"PCB {pcb} 张" if result["has_pcb"] else "无 PCB，已跳过"))
    print(f"文件清单（共 {len(paths)} 个）")
    for path in sorted(paths):
        print(f"  {path}")
    print("未执行实图视觉复核，未联网核验原厂数据手册。"
          "不替代原生 ERC/DRC 与人工签核，不作为打样/通电放行依据。")
    return 0


def _public_payload(value):
    """Keep nested report schemas and relative evidence names while removing local paths."""
    from .convergence import _clean
    if isinstance(value, dict):
        return {k: _public_payload(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_public_payload(v) for v in value]
    if isinstance(value, str):
        if (re.match(r"(?i)^https?://\S+$", value.strip())
                and not re.search(r"(?i)file://|\\|(?<![a-z0-9])[a-z]:[/\\]", value)):
            return value
        if re.search(r"(?i)file://|(?<![a-z0-9])[a-z]:[/\\]|\\\\|pinbridge_epro2_|pb-[0-9a-f]{32}"
                     r"|(?<![\w/:])/(?:home|users|tmp|var|private|mnt|etc|opt|root)/|^/[\w.-]+/", value):
            return _clean(value)
    return value


def _cmd_analyze(args: argparse.Namespace) -> int:
    rules = dict(clearance_mil=validate_clearance_mil(args.clearance_mil),
                 min_power_mil=validate_min_power_mil(args.min_power_mil),
                 min_signal_mil=validate_min_signal_mil(args.min_signal_mil))
    proj_path = _resolve_project_arg(args)
    compact = bool(getattr(args, "compact", False))
    review_mode = bool(getattr(args, "review", False))
    slim_mode = compact or review_mode
    analysis = analyze_project(
        proj_path,
        mcu_designator=getattr(args, "mcu", None),
        include_layout_preview=not slim_mode,
        include_review_summary=review_mode,
        board=getattr(args, "board", None),
    )
    live_data: dict[str, Any] | None = None
    drc_items: list[Any] | None = None

    if args.live:
        sid = _resolve_active_session(args.session, project_path=proj_path)
        page_info = ensure_schematic_open(sid)
        fetched = fetch_netlist_and_drc(sid)
        drc_items = fetched.get("drcViolations") if isinstance(fetched.get("drcViolations"), list) else []
        live_data = {
            "session_id": sid,
            "schematic_page": page_info,
            "component_count": len(fetched.get("components") or []),
            "has_netlist": bool(fetched.get("netlist")),
            "drc_violation_count": len(drc_items),
            "errors": fetched.get("errors") or [],
        }

    drc_zh = translate_drc_violations(drc_items=drc_items, diagnostics=analysis.get("diagnostics"))
    has_unconnected_mcu_suspect = any(
        it.get("code") == "MCU_UNCONNECTED_SUSPECT"
        for it in ((analysis.get("diagnostics") or {}).get("issues") or [])
    )
    live_hint = None
    if not args.live:
        if has_unconnected_mcu_suspect:
            live_hint = (
                "主控解析连通率极端异常，可能存在未兼容的符号坐标变换或工程结构，"
                "建议核对原图或改用嘉立创客户端导出网表（或追加 --live 核对）。"
            )
        elif len(analysis.get("parse_warnings") or []) >= 3:
            live_hint = "离线解析告警较多，建议追加 --live 参数连接嘉立创EDA专业版客户端读取实时网表兜底。"

    # 压缩后 peers 变为字符串，须先按原始引脚信息判断外设驱动。
    l4_constraints = evaluate_l4_pin_constraints(analysis.get("mcu"))
    want_brief = getattr(args, "repair_brief", False)
    payload = {
        **analysis,
        "drc_zh": drc_zh,
        "l4_summary": build_l4_summary(l4_constraints),
    }
    if slim_mode:
        payload = _compact_analyze_payload(payload, keep_review=review_mode)

    if args.sch_view_dir:
        from .sch_render import inspect_and_render_schematic

        payload["sch_view"] = inspect_and_render_schematic(proj_path, args.sch_view_dir, board=args.board)
        if not args.json and not want_brief:
            _print_sch_view(payload["sch_view"])

    if args.pcb_view_dir:
        from .pcb_layout import inspect_and_render_pcb_layout

        check = inspect_and_render_pcb_layout(proj_path, args.pcb_view_dir, board=args.board, analysis=analysis,
                                              **rules)
        payload["layout_check"] = check
        drc_zh.extend(translate_drc_violations(diagnostics=check))
        if not args.json and not want_brief:
            _print_layout(check)
    elif review_mode:
        from .llm_client import resolve_model_vision_capability

        review = payload["visual_review"] = resolve_model_vision_capability()
        if not analysis.get("has_pcb") or analysis.get("pcb_skipped"):
            review.update(visual_review_status="skipped", notice_zh="无有效板图，已跳过坐标初筛与视觉复核。")
        else:
            prefix = "当前模型支持看图，但尚未执行 AI 实图视觉复核。" if review["supports_vision"] is True else ""
            review["notice_zh"] = (
                prefix + "未指定 --pcb-view-dir，未运行图面排版初筛，未执行 PCB 局部实图视觉复核。"
                "器件空间错层与丝印人工可读性待人工确认。"
            )
        if not args.json and not want_brief:
            print(payload["visual_review"]["notice_zh"])

    checked_analysis = dict(analysis, l4_constraints=l4_constraints)
    payload.update(analysis_checks(checked_analysis, payload.get("layout_check"),
                                   deep_requested=bool(args.pcb_view_dir)))
    if want_brief:
        repair_brief = build_repair_brief(checked_analysis, layout_check=payload.get("layout_check"))
        if not args.json:
            print(repair_brief["prompt_markdown"])
            return 0
        payload["repair_brief"] = repair_brief

    if live_hint:
        payload["live_fallback_hint"] = live_hint
    if live_data is not None:
        payload["live"] = live_data

    if args.json:
        payload = _public_payload(payload)
        if slim_mode:
            print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(summary_zh(payload))
    if analysis.get("resolved_from_subdir"):
        print("提示: 已从子目录向上定位到工程根目录。")
    health = analysis.get("project_health") or {}
    if health.get("is_orphan_index"):
        print("提示: 检测到当前 .eprj3 缺少同目录配套原理图文件，请保留完整工程文件夹后再打开。")
    print(
        f"工程: {analysis['project_name'] or proj_path} | "
        f"器件: {analysis['component_count']} | 网络: {analysis['net_count']} | "
        f"未连引脚: {analysis['unconnected_pin_count']} | 解析告警: {len(analysis['parse_warnings'])}"
    )
    if analysis.get("pcb_skipped"):
        print("PCB 状态: 当前工程未包含 .epcb2 板图，已跳过 PCB 检查。")
    elif isinstance(analysis.get("pcb_consistency"), dict) and analysis["pcb_consistency"].get("summary_zh"):
        print(f"PCB 焊盘一致性: {analysis['pcb_consistency']['summary_zh']}")
    mcu = analysis.get("mcu")
    if mcu:
        print(
            f"识别主控: {mcu['designator']} ({mcu['name']}, {mcu['footprint']}, {mcu['lcsc_id']}) "
            f"— 已连 {mcu['connected_pins']}/{mcu['total_pins']} 脚"
        )
        for p in mcu["pins"]:
            if p.get("net") and p.get("role") != "POWER":
                peers = ", ".join(f"{x['designator']}.{x['pin_num']}({x['name']})" for x in (p.get("peers") or [])[:3])
                pol = p.get("polarity_summary")
                pol_suffix = f" | 极性: {pol}" if pol else ""
                print(f"  Pin {p['pin_num']:>2} ({p['pin_name']:<12}) [{p['role']:<10}] -> {p['net']} :: {peers}{pol_suffix}")
    elif not health.get("is_orphan_index") and health.get("has_schematics"):
        print("识别主控: 未检测到主控 MCU（已保留网表与 BOM 体检结果；如为冷门主控可通过 --mcu <位号> 手动指定）")
    if live_data is not None:
        print(
            f"实时编辑器: session={live_data['session_id']} | 在线器件={live_data['component_count']} | "
            f"在联网表={'有' if live_data['has_netlist'] else '无'} | 在线 DRC 条目={live_data['drc_violation_count']}"
        )
        if live_data.get("errors"):
            print(f"在线获取错误: {live_data['errors']}")
    if live_hint:
        print(f"提示: {live_hint}")
    print(f"电气体检与诊断 ({len(drc_zh)} 项):")
    for item in drc_zh:
        print(f"  [{item['severity'].upper()}] {item['code']}: {item['summary_zh']}")
    return 0


def _format_coverage_text(ver: dict[str, Any]) -> str:
    cov = ver.get("signal_coverage")
    if cov is None or ver.get("coverage_applicable") is False:
        return str(ver.get("coverage_display") or "无可核验信号脚 (0/0)")
    return f"{cov * 100:.1f}% ({ver.get('checked_pins', 0)}/{ver.get('expected_signal_pins', 0)})"


def _cmd_generate(args: argparse.Namespace) -> int:
    proj_path = _resolve_project_arg(args)
    llm_client_fn = None
    if getattr(args, "provider", None) or getattr(args, "base_url", None):
        llm_client_fn = make_openai_client(
            provider_id=args.provider or "custom",
            model=args.model,
            base_url=args.base_url,
            proxy_url=args.proxy,
        )

    result = generate_firmware_bundle(
        proj_path,
        args.out,
        pin_overrides=lambda root: load_pin_overrides(normalize_project_key(root)),
        allow_warnings=args.allow_warnings,
        llm_client_fn=llm_client_fn,
        max_llm_retries=args.max_retries,
        pcb_view_dir=args.pcb_view_dir,
        llm_model_name=args.model or PROVIDER_PRESETS.get(args.provider, {}).get("default_model"),
        mcu_designator=getattr(args, "mcu", None),
        board=getattr(args, "board", None),
        hal_target=getattr(args, "hal", "generic"),
    )
    compact = {k: v for k, v in result.items() if k != "analysis"}
    compact["project_name"] = result["analysis"].get("project_name")
    has_unconnected_mcu_suspect = any(
        it.get("code") == "MCU_UNCONNECTED_SUSPECT"
        for it in (((result.get("analysis") or {}).get("diagnostics") or {}).get("issues") or [])
    )
    if has_unconnected_mcu_suspect:
        compact["live_fallback_hint"] = (
            "主控解析连通率极端异常，可能存在未兼容的符号坐标变换或工程结构，"
            '建议核对原图或先运行 python -m pinbridge_eda analyze "<工程路径>" --live 核对客户端实时网表。'
        )
    elif len(result["analysis"].get("parse_warnings") or []) >= 3:
        compact["live_fallback_hint"] = '离线解析告警较多，建议先运行 python -m pinbridge_eda analyze "<工程路径>" --live 核对客户端实时网表。'

    if args.json:
        print(json.dumps(compact, ensure_ascii=False, indent=2))
    else:
        if args.pcb_view_dir:
            _print_layout(result["layout_check"])
        if result.get("blocked"):
            if result.get("block_category") == "NO_MCU_FOUND":
                print("提示: 未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 --mcu <位号> 手动指定。")
                print(f"体检与 BOM 报告已写出: {result['files'].get('report')}")
            else:
                print("安全门禁阻断：以下风险未消除前拒绝生成固件头文件：")
                for reason in result.get("blocking_reasons") or []:
                    print(f"  - {reason}")
                if result.get("guidance_zh"):
                    print(f"处理建议: {result['guidance_zh']}")
                print(f"诊断报告已写出: {result['files'].get('report')}")
        else:
            ver = result.get("verification") or {}
            syn = result.get("syntax_check") or {}
            print(
                f"固件生成完成: ok={result.get('ok')} | 信号引脚覆盖率={_format_coverage_text(ver)}"
            )
            if result.get("pcb_skipped"):
                print("PCB 状态: 当前工程未包含 .epcb2 板图，已正常产出固件代码（跳过 PCB 检查）。")
            if result.get("llm"):
                llm_info = result["llm"]
                print(
                    f"LLM 增强闭环: ok={llm_info.get('ok')} | attempts={llm_info.get('attempts_used')} "
                    f"| repaired_on_retry={llm_info.get('repaired_on_retry')}"
                )
            print(
                f"C 语法核验: {'PASS' if syn.get('ok') else 'FAIL'} "
                f"(compiler={syn.get('compiler') or 'static'}, compiled={syn.get('compiler_checked')})"
            )
            for label, fpath in (result.get("files") or {}).items():
                print(f"  - {label}: {fpath}")
        if compact.get("live_fallback_hint"):
            print(f"提示: {compact['live_fallback_hint']}")
    return 0 if result.get("ok") else 1


def _cmd_verify(args: argparse.Namespace) -> int:
    proj_path = _resolve_project_arg(args)
    header_path = Path(args.header)
    if not header_path.is_file():
        raise FileNotFoundError(f"待校验的头文件不存在: {header_path}")
    source_path = Path(args.source) if args.source else None
    if source_path is not None and not source_path.is_file():
        raise FileNotFoundError(f"待校验的源文件不存在: {source_path}")

    analysis = analyze_project(
        proj_path,
        mcu_designator=getattr(args, "mcu", None),
        board=getattr(args, "board", None),
    )
    header_text = header_path.read_text(encoding="utf-8")
    verify_res = verify_generated_header(header_text, analysis.get("mcu"))
    syntax_res = check_c_syntax(header_path, source_path)
    if not isinstance(verify_res, dict):
        verify_res = {}
    if not isinstance(syntax_res, dict):
        syntax_res = {}

    hal_verification: dict[str, Any] | None = None
    hal_source_arg = getattr(args, "hal_source", None)
    hal_arg = getattr(args, "hal", None)
    requested = getattr(args, "target_compile", False)
    target = infer_compile_target((analysis.get("mcu") or {}).get("name"), hal_arg)
    cross = None
    if hal_source_arg:
        hal_src_path = Path(hal_source_arg)
        if not hal_src_path.is_file():
            raise FileNotFoundError(f"待校验的 HAL 适配源文件不存在: {hal_src_path}")
        hal_verification = verify_hal_source(
            hal_src_path.read_text(encoding="utf-8"),
            target if requested else hal_arg or "generic",
            analysis,
            header_text=header_text,
            hal_file_path=hal_src_path,
            out_dir=header_path.parent,
            target_compile=requested,
        )
        if not isinstance(hal_verification, dict):
            hal_verification = {}
        cross = hal_verification.get("target_compile")
    elif requested:
        cross = run_target_cross_compile(target, source_path, include_dirs=[header_path.parent])
        if isinstance(cross, dict) and cross.get("status") == "compile_failed":
            verify_res["ok"] = False
            verify_res.setdefault("errors", []).append("TARGET_COMPILE_FAILED: " + str(cross.get("message") or "目标编译失败"))

    overall_ok = bool(
        verify_res.get("ok")
        and syntax_res.get("ok")
        and (hal_verification is None or hal_verification.get("ok"))
    )
    verification_level = resolve_verification_level(verify_res, syntax_res)
    if hal_verification is not None and not hal_verification.get("ok"):
        verification_level = "failed"
    payload = {
        "ok": overall_ok,
        "verification_level": verification_level,
        "project_name": analysis.get("project_name"),
        "project_root": analysis.get("project_root"),
        "mcu": (analysis.get("mcu") or {}).get("designator"),
        "header": str(header_path),
        "source": str(source_path) if source_path else None,
        "verification": verify_res,
        "syntax_check": syntax_res,
    }
    if hal_verification is not None:
        payload["hal_verification"] = hal_verification
    from .evidence import compact_fingerprint
    if fp := compact_fingerprint(analysis.get("evidence_fingerprint")):
        payload["evidence_fingerprint"] = fp
    payload.update(verification_checks(verify_res, syntax_res, cross, requested=requested, hal=hal_verification))
    if isinstance(cross, dict):
        payload["target_compile"] = cross
        if not args.json:
            print(f"目标编译 {target} [{cross.get('status', 'UNKNOWN')}] {cross.get('message', '')}")
    if args.json:
        print(json.dumps(_public_payload(payload), ensure_ascii=False, indent=2))
    else:
        print(summary_zh(payload))
        if verification_level == "compiled":
            level_desc = f"宿主 C 编译器通过（compiler={syntax_res.get('compiler')}，仍需目标 SDK 编译）"
        elif verification_level == "static_only":
            level_desc = "仅静态语法通过（未执行 C 编译器）"
        else:
            level_desc = "校验失败"
        print(
            f"引脚网表与编译校验: {'PASS' if overall_ok else 'FAIL'} [{verification_level}: {level_desc}] | "
            f"引脚覆盖={_format_coverage_text(verify_res)}"
        )
        for err in (verify_res.get("errors") or []) + (syntax_res.get("errors") or []):
            print(f"  - {err}")
    return 0 if overall_ok else 1


def _cmd_diff(args: argparse.Namespace) -> int:
    report_only = bool(getattr(args, "report_only", False))
    if args.out:
        result = write_diff_bundle(
            args.v1_dir,
            args.v2_dir,
            args.out,
            v1_header_path=args.v1_header,
            report_only=report_only,
            board=getattr(args, "board", None),
        )
    else:
        result = diff_projects(
            args.v1_dir,
            args.v2_dir,
            v1_header_path=args.v1_header,
            report_only=report_only,
            board=getattr(args, "board", None),
        )

    if args.highlight:
        ht = result.get("highlight_targets") or {}
        comps = ht.get("components") or []
        nets = ht.get("nets") or []
        if comps or nets:
            try:
                sid = _resolve_active_session(args.session, project_path=args.v2_dir)
                ensure_schematic_open(sid)
                hl_res = highlight_targets(sid, components=comps or None, nets=nets or None, zoom=True)
                result["live_highlight"] = {"session_id": sid, **hl_res}
            except Exception as exc:  # Optional editor integration must not discard the offline result.
                result["live_highlight"] = {"ok": False, "skipped": True, "error": str(exc)}
        else:
            result["live_highlight"] = {"ok": False, "skipped": True, "reason": "无受影响器件或网络"}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_diff_markdown(result))
        if result.get("files"):
            print("已写出 Diff 产物:")
            for k, v in result["files"].items():
                print(f"  - {k}: {v}")
        live = result.get("live_highlight")
        if live and live.get("skipped"):
            print(f"编辑器联动高亮已跳过（离线 Diff 结果已保留）：{live.get('error') or live.get('reason')}")
        elif live:
            print(f"编辑器联动高亮结果: {json.dumps(live, ensure_ascii=False)}")
    return 0


def _cmd_highlight(args: argparse.Namespace) -> int:
    comps = _split_csv(args.components)
    pins = _split_csv(args.pins)
    nets = _split_csv(args.nets)
    if not (comps or pins or nets):
        raise ValueError("请至少通过 --components、--pins 或 --nets 指定一个高亮目标")

    opened_sid: str | None = None
    sid = args.session
    cleanup_error = None
    try:
        if not sid:
            if args.project:
                opened = open_project(args.project, headless=False)
                sid = str(opened["sessionId"])
                opened_sid = sid
            else:
                sid = _resolve_active_session(None)

        page_info = ensure_schematic_open(sid)
        hl_res = highlight_targets(
            sid,
            components=comps or None,
            pins=pins or None,
            nets=nets or None,
            zoom=not args.no_zoom,
        )
        payload = {
            "session_id": sid,
            "schematic_page": page_info,
            "targets": {"components": comps, "pins": pins, "nets": nets},
            "highlight": hl_res,
        }
    finally:
        if opened_sid and args.close_after:
            try:
                close_session(opened_sid, destroy=True)
            except Exception as exc:
                cleanup_error = str(exc)

    if cleanup_error is not None:
        payload["cleanup_error"] = cleanup_error
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            f"画布高亮完成 (session={sid}): crossProbed={hl_res.get('crossProbed')}, "
            f"selectedCount={hl_res.get('selectedCount')}, zoomed={hl_res.get('zoomed')}"
        )
        if cleanup_error is not None:
            print(f"会话清理失败: {cleanup_error}", file=sys.stderr)
    return 0 if (hl_res.get("crossProbed") or hl_res.get("selected")) else 1


def _cmd_bench(args: argparse.Namespace) -> int:
    if args.list_providers:
        providers = [
            {
                "id": pid,
                "vendor": meta["vendor"],
                "tier": meta.get("tier", "economy"),
                "default_model": meta["default_model"],
                "supports_vision": bool(meta.get("supports_vision", False)),
                "env_key": meta["env_key"],
                "base_url": meta["base_url"],
            }
            for pid, meta in PROVIDER_PRESETS.items()
        ]
        if args.json:
            print(json.dumps({"providers": providers}, ensure_ascii=False, indent=2))
        else:
            print("已预置多厂商模型模板:")
            for item in providers:
                print(
                    f"  - {item['id']:<18} | {item['tier']:<8} | {item['vendor']:<18} | model={item['default_model']} | env={item['env_key']} [vision={'yes' if item['supports_vision'] else 'no'}]"
                )
            print(
                "\n合规提醒: Token Plan / Coding Plan 等订阅套餐（含 sk-sp- 密钥与订阅专属端点）"
                "仅限个人在官方许可编程宿主内交互使用，严禁用于 bench 自动化批量压测。"
            )
        return 0

    if not args.project_dir:
        raise ValueError("请指定工程目录 <project_dir>，或使用 --list-providers 查看厂商列表")

    analysis = analyze_project(args.project_dir)
    if args.dry_run:
        messages = build_compact_topology_prompt(analysis)
        mcu = analysis.get("mcu") or {}
        sig_count = sum(1 for p in (mcu.get("pins") or []) if p.get("net") and p.get("role") != "POWER")
        payload = {
            "dry_run": True,
            "provider": args.provider,
            "project_name": analysis.get("project_name"),
            "signal_pin_count": sig_count,
            "prompt_chars": sum(len(m["content"]) for m in messages),
            "messages": messages,
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(
                f"[Dry-Run] 工程={payload['project_name']} | 信号脚={sig_count} | "
                f"Prompt 总字符={payload['prompt_chars']}"
            )
        return 0

    meta = PROVIDER_PRESETS.get(args.provider) or {}
    resolved_url = args.base_url or str(meta.get("base_url") or "")
    env_key = str(meta.get("env_key") or "OPENAI_API_KEY")
    api_key = os.environ.get(env_key, "").strip()
    eligible, reason = check_benchmark_eligibility(api_key, resolved_url)
    if not eligible:
        raise ValueError(reason)

    client_fn = make_openai_client(
        provider_id=args.provider,
        model=args.model,
        base_url=args.base_url,
        proxy_url=args.proxy,
    )
    res = enhance_with_verification_loop(analysis, client_fn, max_retries=args.max_retries)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        ver = res.get("verification") or {}
        cov_text = (
            str(ver.get("coverage_display") or "无可核验信号脚 (0/0)")
            if ver.get("signal_coverage") is None
            else f"{ver['signal_coverage'] * 100:.1f}%"
        )
        print(
            f"模型实测完成: ok={res.get('ok')} | attempts={res.get('attempts_used')} | "
            f"coverage={cov_text}"
        )
    return 0 if res.get("ok") else 1


def _cmd_web(args: argparse.Namespace) -> int:
    from pinbridge_eda.web.server import serve_workbench

    return serve_workbench(host=args.host, port=args.port, open_browser=not args.no_open)


def _cmd_mcp(args: argparse.Namespace) -> int:
    from pinbridge_eda.mcp_server import serve_mcp_stdio

    return serve_mcp_stdio(framing_mode=args.framing)


def _cmd_baseline(args):
    from .evidence import verify_evidence_binding
    from .requirements import write_requirements_draft

    if args.project_dir and args.project_opt:
        raise ValueError("工程位置参数与 --project 只能指定一个")
    project = _resolve_project_arg(args)
    if args.command == "req-init":
        draft = write_requirements_draft(project, args.out, board=args.board, mcu=args.mcu)
        result = dict(ok=True, message_zh="已写出需求草案，请人工确认", **draft)
    else:
        result = verify_evidence_binding(project, args.report)
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result["message_zh"])
    return 0 if result["ok"] else 1


def _cmd_agent_gate(args: argparse.Namespace) -> int:
    from .agent_workflow import run_agent_gate

    if args.project_dir and args.project_opt:
        raise ValueError("工程位置参数与 --project 只能指定一个")
    result = run_agent_gate(
        _resolve_project_arg(args), args.run_dir, args.stage, profile=args.profile,
        native_report=args.native_report, native_kind=args.native_kind, accept_p1=args.accept_p1,
        board=args.board, mcu=args.mcu, header=args.header, source=args.source, hal=args.hal,
        hal_source=args.hal_source, target_compile=args.target_compile, label=args.label,
        evidence_report=args.evidence_report, requirements=args.requirements,
        allow_functional_regression=args.allow_functional_regression)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["decision"], *result["decision_reasons"])
        print("未请求（SKIPPED）", "、".join(result["skipped_checks"]))
        for item in result["accepted_p1_records"]:
            print(item["p1_id"], item["message_zh"], item["reason"])
    return 0 if result["decision"] == "READY_FOR_NEXT_STAGE" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pinbridge",
        description="PinBridge-EDA：面向嘉立创EDA专业版的原理图网表提取、固件桥接、改版 Diff 与画布高亮 CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    from .agent_workflow import STAGES

    gate = sub.add_parser("agent-gate", help="宿主工作流阶段门禁与离线留证")
    gate.add_argument("project_dir", nargs="?", metavar="project_or_snapshot")
    gate.add_argument("--project", dest="project_opt")
    gate.add_argument("--run-dir", required=True, help="原工程外的独立会话目录")
    gate.add_argument("--stage", choices=STAGES, required=True)
    gate.add_argument("--native-kind", type=str.lower, choices=("erc", "drc"))
    gate.add_argument("--accept-p1", action="append", metavar="ID_OR_CODE:REASON")
    for option in ("profile", "native-report", "board", "mcu", "header", "source", "hal",
                   "hal-source", "label"):
        gate.add_argument("--" + option)
    for option in ("target-compile", "allow-functional-regression", "json"):
        gate.add_argument("--" + option, action="store_true")
    check = sub.add_parser("check-evidence", help="核对报告与当前工程指纹")
    init = sub.add_parser("req-init", help="生成需求清单草案")
    for command in (check, init):
        command.add_argument("project_dir", nargs="?")
        command.add_argument("--project", dest="project_opt")
        command.add_argument("--json", action="store_true")
        command.set_defaults(func=_cmd_baseline)
    check.add_argument("--report", required=True)
    init.add_argument("--out", required=True)
    init.add_argument("--board")
    init.add_argument("--mcu")
    gate.add_argument("--evidence-report")
    gate.add_argument("--requirements")
    gate.set_defaults(func=_cmd_agent_gate)

    doctor = sub.add_parser("doctor", help="只读离线体检，检查可选工具路径，不启动客户端")
    doctor.add_argument("--json", action="store_true", help="输出结构化 JSON")
    doctor.set_defaults(func=_cmd_doctor)

    p_probe = sub.add_parser("probe", help="探测本机 lceda-pro CLI 与 API 元数据")
    p_probe.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_probe.set_defaults(func=_cmd_probe)

    view = sub.add_parser("pcb-view", help="离线 PCB 图面初筛与 SVG 渲染")
    view.add_argument("project_dir", nargs="?")
    view.add_argument("--project", dest="project_opt")
    view.add_argument("--out-dir", required=True)
    view.add_argument("--board")
    view.add_argument("--max-crops", type=int, default=8)
    view.add_argument("--provider", help="仅标注模型能力，不调用网络")
    view.add_argument("--model")
    view.add_argument("--json", action="store_true")
    view.set_defaults(func=_cmd_pcb_view)

    sch = sub.add_parser("sch-view", help="离线渲染原理图各页及布局疑点局部 SVG")
    sch.add_argument("project_dir", nargs="?")
    sch.add_argument("--project", dest="project_opt")
    sch.add_argument("--out", "--out-dir", dest="out", required=True)
    sch.add_argument("--board")
    sch.add_argument("--max-crops", type=int, default=4)
    sch.add_argument("--provider", help="仅标注模型能力，不调用网络")
    sch.add_argument("--model")
    sch.add_argument("--json", action="store_true")
    sch.set_defaults(func=_cmd_sch_view)

    convergence = sub.add_parser("convergence", help="比较至少两轮工程或分析 JSON，生成返工收敛账本")
    convergence.add_argument("snapshots", nargs="+")
    convergence.add_argument("--label", action="append", help="按快照顺序逐次指定标签")
    convergence.add_argument("--out", help="写入 JSON、Markdown 和 SVG 的目录")
    convergence.add_argument("--json", action="store_true")
    convergence.add_argument("--requirements")
    convergence.set_defaults(func=_cmd_convergence)

    report = sub.add_parser("report", help="导出离线单文件 HTML 签核报告")
    report.add_argument("project")
    report.add_argument("--out", required=True, help="工程目录外的 .html 文件")
    report.add_argument("--board")
    report.add_argument("--mcu")
    report.add_argument("--json", action="store_true")
    report.set_defaults(func=_cmd_report)

    pack = sub.add_parser("review-pack", help="离线导出脱敏原理图与 PCB 多模态审板包")
    pack.add_argument("project_dir", nargs="?")
    pack.add_argument("--project", dest="project_opt")
    pack.add_argument("--out", "--out-dir", required=True)
    pack.add_argument("--board")
    pack.add_argument("--mcu")
    pack.add_argument("--json", action="store_true")
    pack.set_defaults(func=_cmd_review_pack)

    p_analyze = sub.add_parser(
        "analyze",
        help="解析 .eprj3 / .epro2 工程网表、识别主控引脚并执行假连接体检",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "解析 .eprj3 文件夹工程或网页导出的 .epro2 / .epru 工程网表、识别主控引脚并执行假连接体检。\n"
            "输出模式区别（--json）：\n"
            "  - 默认完整模式：输出 mcu、diagnostics、power_on_review，以及全量 components、key_components、power_summary、wires、bounds、layout_preview；\n"
            "  - --review 模式：中档供电审查模式（~10-25 KB），保留 --compact 全部内容及 power_summary / key_components / power_on_review，剔除庞大 wires 与 layout_preview；\n"
            "  - --compact 模式：精简写代码模式（~7 KB），省略上述全量清单与坐标图元，仅保留精简 mcu.pins、unconnected_pins、diagnostics 与 power_on_review。"
        ),
    )
    p_analyze.add_argument("project_dir", nargs="?", help=".eprj3 工程目录、索引文件或 .epro2 压缩包路径")
    p_analyze.add_argument("--project", dest="project_opt", help="工程目录、.eprj3 索引或 .epro2 路径（位置参数别名）")
    p_analyze.add_argument("--mcu", help="手动指定主控芯片位号（如 U1）")
    p_analyze.add_argument("--board", help="多 BOARD 工程中指定要分析的板卡名称（默认自动选择主板）")
    p_analyze.add_argument("--live", action="store_true", help="同时连接活跃编辑器会话获取在线网表与 SCH_Drc")
    p_analyze.add_argument("--session", help="指定 lceda-pro 会话 ID")
    p_analyze.add_argument(
        "--compact",
        action="store_true",
        help="精简 AI 写代码输出模式：跳过全量器件与 layout_preview，显著压缩 JSON 体积",
    )
    p_analyze.add_argument(
        "--review",
        action="store_true",
        help="中档供电审查输出模式：在精简拓扑外额外保留 power_summary 与 key_components，跳过庞大 wires 与 layout_preview",
    )
    p_analyze.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_analyze.add_argument("--pcb-view-dir", help="离线生成 PCB 总览和局部 SVG 的目录")
    p_analyze.add_argument("--sch-view-dir", help="离线生成原理图总览和局部 SVG 的目录")
    for command in (view, p_analyze, pack, convergence, report):
        command.add_argument("--clearance-mil", type=float, default=DEFAULT_CLEARANCE_MIL,
                             help="PCB 同层异网最小铜间距，范围 0.5 至 50 mil（默认 4.5）")
    for command in (view, p_analyze, convergence, report):
        command.add_argument("--min-power-mil", type=float, default=DEFAULT_MIN_POWER_MIL, help="电源线宽下限（默认 8 mil）")
        command.add_argument("--min-signal-mil", type=float, default=None, help="信号线宽下限（默认关闭，单位 mil）")
    p_analyze.add_argument("--repair-brief", action="store_true", help="输出脱敏画板返工单，JSON 模式附加 repair_brief")
    p_analyze.set_defaults(func=_cmd_analyze)

    p_gen = sub.add_parser("generate", help="生成 board_pins.h、bringup_test.c、report.md 并执行引脚网表校验")
    p_gen.add_argument("project_dir", nargs="?", help=".eprj3 工程目录、索引文件或 .epro2 压缩包路径")
    p_gen.add_argument("--project", dest="project_opt", help="工程目录、.eprj3 索引或 .epro2 路径（位置参数别名）")
    p_gen.add_argument("--mcu", help="手动指定主控芯片位号（如 U1）")
    p_gen.add_argument("--board", help="多 BOARD 工程中指定要分析的板卡名称（默认自动选择主板）")
    p_gen.add_argument("--out", required=True, help="输出目录")
    p_gen.add_argument("--allow-warnings", action="store_true", help="仅人工放行 MCU_UNCONNECTED_SUSPECT 解析疑虑")
    p_gen.add_argument(
        "--hal",
        choices=SUPPORTED_HAL_TARGETS,
        default="generic",
        help="可选输出独立 HAL 适配层（generic / stm32 / stc51 / esp32 / ch32）",
    )
    p_gen.add_argument("--provider", help="可选预置模型厂商 ID（启用 LLM 生成 + 网表一致性门禁自修复闭环）")
    p_gen.add_argument("--model", help="覆盖默认模型名")
    p_gen.add_argument("--base-url", help="覆盖 API Base URL")
    p_gen.add_argument("--proxy", help="可选 HTTP/HTTPS 代理，如 http://127.0.0.1:8080")
    p_gen.add_argument("--max-retries", type=int, default=1, help="LLM 门禁自修复最大重试次数")
    p_gen.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_gen.add_argument("--pcb-view-dir", help="离线生成 PCB 总览和局部 SVG 的目录")
    p_gen.set_defaults(func=_cmd_generate)

    p_verify = sub.add_parser("verify", help="对外部编程宿主编写的 board_pins.h / C 代码执行网表一致性与编译校验")
    p_verify.add_argument("project_dir", nargs="?", help=".eprj3 工程目录、索引文件或 .epro2 压缩包路径")
    p_verify.add_argument("--project", dest="project_opt", help="工程目录、.eprj3 索引或 .epro2 路径（位置参数别名）")
    p_verify.add_argument("--header", required=True, help="待校验的 board_pins.h 文件路径")
    p_verify.add_argument("--source", help="可选的配套 .c 源文件路径（例如 bringup_test.c）")
    p_verify.add_argument("--hal", choices=SUPPORTED_HAL_TARGETS, help="可选指定待核验的 HAL 适配层目标")
    p_verify.add_argument("--target-compile", action="store_true", default=False, help="尝试目标工具链单文件编译")
    p_verify.add_argument("--hal-source", help="可选的独立 HAL 适配层 .c 文件路径")
    p_verify.add_argument("--mcu", help="手动指定主控芯片位号（如 U1）")
    p_verify.add_argument("--board", help="多 BOARD 工程中指定要校验的板卡名称（默认自动选择主板）")
    p_verify.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_verify.set_defaults(func=_cmd_verify)

    p_diff = sub.add_parser("diff", help="对比 V1/V2 工程电气语义变更并生成 board_pins.h 更新补丁")
    p_diff.add_argument("v1_dir", help="V1 工程目录、.eprj3 索引或 .epro2 文件")
    p_diff.add_argument("v2_dir", help="V2 工程目录、.eprj3 索引或 .epro2 文件")
    p_diff.add_argument("--v1-header", help="可选的 V1 已有 board_pins.h 文件路径")
    p_diff.add_argument("--board", help="两版共同选择的板名或 UUID")
    p_diff.add_argument("--out", help="可选的报告与补丁输出目录")
    p_diff.add_argument("--report-only", action="store_true", help="仅输出中文改版报告与结构化差异 JSON，不生成 board_pins.patch 代码补丁")
    p_diff.add_argument("--highlight", action="store_true", help="自动在活跃编辑器中交叉高亮受影响器件与网络")
    p_diff.add_argument("--session", help="指定 lceda-pro 会话 ID")
    p_diff.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_diff.set_defaults(func=_cmd_diff)

    p_hl = sub.add_parser("highlight", help="在嘉立创EDA原理图画布中按位号/引脚/网络实时高亮定位")
    p_hl.add_argument("--session", help="已有 lceda-pro 会话 ID")
    p_hl.add_argument("--project", help="若无现成会话，临时打开指定 .eprj3 工程")
    p_hl.add_argument("--components", help="逗号分隔位号列表，如 U1,U5")
    p_hl.add_argument("--pins", help="逗号分隔引脚列表，如 U1.1,U1.2")
    p_hl.add_argument("--nets", help="逗号分隔网络名列表，如 IMU_CS,LED_STATUS")
    p_hl.add_argument("--no-zoom", action="store_true", help="高亮后不自动缩放居中")
    p_hl.add_argument("--close-after", action="store_true", help="若由 --project 临时打开会话，高亮后自动销毁会话")
    p_hl.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_hl.set_defaults(func=_cmd_highlight)

    p_bench = sub.add_parser(
        "bench",
        help="多厂商模型单工程调用与网表一致性门禁自修复验证（仅限按量 API，严禁使用订阅套餐压测）",
        description="多厂商按量 API 单工程调用与门禁自修复验证。合规红线：严禁将 Token Plan / Coding Plan 订阅套餐（含 sk-sp-）用于自动化压测。",
    )
    p_bench.add_argument("project_dir", nargs="?", help=".eprj3 工程目录、索引文件或 .epro2 压缩包路径")
    p_bench.add_argument("--provider", default="aliyun_qwen", help="预置厂商 ID（默认 aliyun_qwen）")
    p_bench.add_argument("--model", help="覆盖默认模型名")
    p_bench.add_argument("--base-url", help="覆盖 API Base URL")
    p_bench.add_argument("--proxy", help="可选 HTTP/HTTPS 代理，如 http://127.0.0.1:8080")
    p_bench.add_argument("--max-retries", type=int, default=1, help="门禁失败后的最大自修复重试次数")
    p_bench.add_argument("--list-providers", action="store_true", help="列出预置的多厂商模型端点模板（共 12 家，含 OpenAI、MiniMax）")
    p_bench.add_argument("--dry-run", action="store_true", help="仅构造低 Token 拓扑 Prompt，不发起真实网络请求")
    p_bench.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_bench.set_defaults(func=_cmd_bench)

    p_web = sub.add_parser("web", help="启动零第三方依赖本地网页工作台")
    p_web.add_argument("--host", default="127.0.0.1", help="监听主机地址（默认 127.0.0.1）")
    p_web.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765，占用时自动顺延）")
    p_web.add_argument("--no-open", action="store_true", help="仅启动服务，不自动打开浏览器")
    p_web.set_defaults(func=_cmd_web)

    p_mcp = sub.add_parser("mcp", help="启动零第三方依赖标准 stdio MCP Server（JSON-RPC 2.0）")
    p_mcp.add_argument(
        "--framing",
        choices=_MCP_FRAMING_OPTIONS,
        default="auto",
        help="stdio 帧格式（默认 auto 自动匹配请求格式）",
    )
    p_mcp.set_defaults(func=_cmd_mcp)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 总入口。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in {"convergence", "report", "agent-gate", "check-evidence", "req-init"}:
        from .convergence import _clean

        try:
            return args.func(args)
        except (ValueError, OSError) as exc:
            code = getattr(exc, "code", None)
            if isinstance(exc, MultiProjectParentError):
                code = "MULTI_PROJECT_PARENT_DIR"
            message = _clean(exc) if not isinstance(exc, OSError) or not exc.filename else "文件不存在或无法访问"
            if args.json:
                print(json.dumps({"ok": False, "error": message, **({"code": code} if code else {})}, ensure_ascii=False))
            else:
                print(f"错误: {message}", file=sys.stderr)
            return 2
    try:
        return int(args.func(args))
    except MultiProjectParentError as exc:
        if getattr(args, "json", False):
            err_payload: dict[str, Any] = {
                "ok": False,
                "code": "MULTI_PROJECT_PARENT_DIR",
                "error": str(exc),
                "parent_dir": exc.parent_dir,
                "discovered_projects": exc.discovered_projects,
                "hint": exc.hint,
            }
            if exc.suggested_diff_pairs:
                err_payload["suggested_diff_pairs"] = exc.suggested_diff_pairs
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(str(exc), file=sys.stderr)
            if exc.discovered_projects:
                sample_dir = exc.discovered_projects[0]["project_dir"]
                print(f'示例命令: python -m pinbridge_eda analyze "{sample_dir}" --compact --json', file=sys.stderr)
            if exc.suggested_diff_pairs:
                print(f"改版对比示例: {exc.suggested_diff_pairs[0]['suggested_command']}", file=sys.stderr)
        return 2
    except Epro2FormatError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "code": exc.code, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"错误 [{exc.code}]: {exc}", file=sys.stderr)
        return 2
    except (LcedaBridgeError, LlmClientError, ValueError, OSError) as exc:
        if getattr(args, "json", False):
            payload = {"ok": False, "error": str(exc)}
            if isinstance(exc, OSError):
                payload["code"] = getattr(exc, "code", "IO_ERROR")
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
