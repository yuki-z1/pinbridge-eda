"""离线导出可分享的原理图与 PCB 审板材料。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

from .firmware.storage_and_gate import _atomic_write_text, _guard_output_path, _guard_pcb_outputs
from .firmware_gen import translate_drc_violations
from .l4_pin_constraints import build_l4_summary, evaluate_l4_pin_constraints
from .pcb_deep_rules import DEFAULT_CLEARANCE_MIL, validate_clearance_mil
from .pcb_layout import inspect_and_render_pcb_layout
from .pinout_preview import build_pinout_preview
from .repair_brief import _safe_basename, _sanitize_text, build_repair_brief
from .sch_render import inspect_and_render_schematic
from .topology_engine import analyze_project

_TARGETS = ("compact.json", "repair_brief.md", "repair_brief.json", "pinout_preview.svg",
            "REVIEW_PROMPT.md", "manifest.json")
_PRIVATE = {"project_root", "index_file", "resolved_from_subdir", "path", "overview_svg"}
_SHARE = re.compile(r"(?<![:/])//[^/\s]+/[^\s]+")


def _clean_line(line: str) -> str:
    # 正斜杠形式的 UNC 路径也可能嵌在诊断消息中。
    line = _SHARE.sub(lambda match: _safe_basename(match.group()), line)
    return re.sub(r"(?i)pinbridge_epro2_[\w-]*", "[redacted]", _sanitize_text(line))


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {_clean(k): _clean(_safe_basename(v) if k == "file" and isinstance(v, str) else v)
                for k, v in value.items() if k not in _PRIVATE}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, str):
        # 分行处理以保留返工单的 Markdown 结构。
        return "\n".join(_clean_line(line) for line in value.split("\n"))
    return value


def _preflight(root: Path, max_crops: int) -> None:
    for directory in (root, root / "sch", root / "pcb"):
        _guard_output_path(directory)
        if directory.exists() and not directory.is_dir():
            raise NotADirectoryError("审板包输出目录已被文件占用")
    for name in _TARGETS:
        _guard_output_path(root / name)
        if (root / name).is_dir():
            raise IsADirectoryError(f"审板包文件名已被目录占用 {name}")
    _guard_pcb_outputs(root / "pcb", max_crops)
    # 同时涵盖页数未知的原理图和深度检查裁剪图。
    for folder in ("sch", "pcb"):
        for path in (root / folder).glob("*.svg"):
            _guard_output_path(path)


def _prompt(meta: dict, paths: list[str]) -> str:
    summary = meta["summary"]
    mcu = meta["mcu"] or {}
    label = " ".join(str(mcu[k]) for k in ("designator", "name") if mcu.get(k)) or "未识别"
    board = "含 PCB" if meta["has_pcb"] else "无 PCB，已跳过"
    files = "\n".join(f"- `{name}`" for name in sorted(paths))
    pins = "与 `pinout_preview.svg`" if meta["pinout_preview_available"] else "（无引脚预览）"
    return f"""# 多模态审板 · {meta['project_name']}

主控 {label} · 器件 {summary['component_count']} 个 · 网络 {summary['net_count']} 条
原理图 {meta['sheet_count']} 页 · {board} · clearance_mil = {meta['clearance_mil']}
P0 {summary['p0_count']} 项 · P1 {summary['p1_count']} 项

## 文件清单
{files}

## 四步审板
1. 先读 `repair_brief.md` 与 `compact.json`，核对 P0 硬阻断项与 L4 引脚约束。
2. 有原理图时亲眼看 `sch/` 原理图总览和局部图{pins}，检查叠字、符号重叠、器件反插、极性接反与图框越界。
3. 有 PCB 时亲眼看 `pcb/` 总览和局部图，检查丝印压焊盘、大功率散热与铺铜回流、去耦与晶振布局、
   射频天线净空，以及板边、间距、飞线与焊环。
4. 按 P0/P1 输出可执行整改清单，逐项列明图页、位号、网络、证据、改法与复验步骤。
   缺图或无法看图时明确标注未复核。请重申以下边界。

本审板包 visual_review_executed=false，未执行实图视觉复核，未联网核验原厂数据手册，待人工确认。
不替代原生 ERC/DRC 与人工签核，不作为打样/通电放行依据。
"""


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def export_review_pack(
    project_path: str | Path,
    out_dir: str | Path,
    *,
    board: str | None = None,
    mcu_designator: str | None = None,
    clearance_mil: float = DEFAULT_CLEARANCE_MIL,
    max_sch_crops: int = 8,
    max_pcb_crops: int = 8,
) -> dict[str, Any]:
    """只读分析指定板，按本次实际写入的字节生成清单。"""
    from .cli import _compact_analyze_payload

    clearance = validate_clearance_mil(clearance_mil)
    if not str(out_dir).strip():
        raise ValueError("请指定审板包输出目录")
    root = Path(out_dir)
    _preflight(root, max_pcb_crops)
    analysis = analyze_project(project_path, mcu_designator=mcu_designator, include_layout_preview=False,
                               include_review_summary=True, board=board)
    if root.resolve().is_relative_to(Path(analysis["project_root"]).resolve()):
        raise PermissionError("请将审板包输出到原工程目录外")
    l4 = evaluate_l4_pin_constraints(analysis.get("mcu"))
    l4_summary = build_l4_summary(l4)
    drc = translate_drc_violations(diagnostics=analysis.get("diagnostics"))
    enriched = {**analysis, "l4_constraints": l4}
    compact = _clean(_compact_analyze_payload(
        {**enriched, "drc_zh": drc, "l4_summary": l4_summary}, keep_review=True))
    pinout = build_pinout_preview(analysis)
    files = []

    def publish(name: str, data: bytes | str) -> None:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        raw = raw.replace(b"\r\n", b"\n")
        _atomic_write_text(root / name, raw)
        files.append(dict(path=name, kind=Path(name).suffix[1:], bytes=len(raw),
                          sha256=hashlib.sha256(raw).hexdigest()))

    # 渲染器只接触隔离目录，确保最终 SVG 也通过原子写入，且不收录旧文件。
    root.mkdir(parents=True, exist_ok=True)
    stage = root / f".review-{uuid4().hex}"
    # Windows 继承输出目录 ACL，兼容受限进程。
    stage.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        sch = inspect_and_render_schematic(project_path, stage / "sch", board=board, max_crops=max_sch_crops)
        pcb = inspect_and_render_pcb_layout(project_path, stage / "pcb", board=board, max_crops=max_pcb_crops,
                                            analysis=analysis, clearance_mil=clearance)
        images = [sheet["overview_svg"] for sheet in sch["sheets"]]
        if pcb["has_pcb"]:
            images.append(pcb["overview_svg"])
        for view in (sch, pcb, pcb["deep_check"]):
            images.extend(crop["path"] for crop in view["crops"])
        for image in images:
            svg = Path(image)
            _guard_output_path(svg)
            publish(svg.relative_to(stage).as_posix(), svg.read_bytes())
    finally:
        shutil.rmtree(stage)

    brief = _clean(build_repair_brief(enriched, layout_check=pcb))
    publish("compact.json", _json(compact))
    publish("repair_brief.md", brief["prompt_markdown"] + "\n")
    publish("repair_brief.json", _json(brief))
    available = bool(pinout["available"] and pinout["svg"])
    if available:
        publish("pinout_preview.svg", pinout["svg"])

    summary = {key: brief[key] for key in ("status", "ready_for_firmware", "p0_count", "p1_count")}
    summary.update(component_count=analysis["component_count"], net_count=analysis["net_count"],
                   l4_error_count=l4_summary["error_count"], l4_warning_count=l4_summary["warning_count"],
                   sch_issue_counts=sch["issue_counts"], pcb_issue_counts=pcb["issue_counts"],
                   pcb_deep_counts=pcb["deep_check"]["counts"])
    mcu = compact.get("mcu")
    has_images = sch["has_schematics"] or pcb["has_pcb"] or available
    manifest = dict(
        schema_version="1.0", project_name=compact["project_name"],
        mcu={k: mcu.get(k) for k in ("designator", "name", "footprint", "total_pins")} if mcu else None,
        clearance_mil=clearance, has_schematics=sch["has_schematics"], sheet_count=sch["sheet_count"],
        has_pcb=pcb["has_pcb"], pcb_skipped=pcb["pcb_skipped"], pinout_preview_available=available,
        visual_review_executed=False, visual_review_status="not_executed" if has_images else "skipped",
        summary=summary,
    )
    paths = [item["path"] for item in files] + ["REVIEW_PROMPT.md", "manifest.json"]
    publish("REVIEW_PROMPT.md", _prompt(manifest, paths))
    manifest["files"] = sorted(files, key=lambda item: item["path"])
    _atomic_write_text(root / "manifest.json", _json(manifest).encode("utf-8"))
    return {"ok": True, **manifest}
