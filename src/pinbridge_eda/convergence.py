"""Offline, chronological repair ledger. No snapshot paths are stored in the ledger."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import struct
import tempfile
import time
import unicodedata
import zipfile
from collections import Counter
from contextlib import contextmanager
from html import escape
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import epro2_loader as loader
from .firmware.storage_and_gate import _atomic_write_text, _guard_output_path
from .l4_pin_constraints import build_l4_summary, evaluate_l4_pin_constraints
from .pcb_deep_rules import (
    DEFAULT_CLEARANCE_MIL, DEFAULT_MIN_POWER_MIL, validate_clearance_mil,
    validate_min_power_mil, validate_min_signal_mil,
)
from .pcb_layout import inspect_and_render_pcb_layout
from .repair_brief import _safe_basename, _sanitize_text, build_repair_brief
from .topology_engine import analyze_project

_ARCHIVES = {".epro2", ".epru", ".zip"}
_MAX_PLAIN_ZIP_ENTRIES = 512
_MAX_PLAIN_ZIP_BYTES = loader.MAX_EPRO2_ARCHIVE_BYTES
_DISCLAIMER = "收敛仅表示末轮静态问题清零，不能替代原厂数据手册核验、原生 ERC/DRC 与人工通电审查。"


def _clean(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"[\x00-\x1f\ud800-\udfff\ufffe\uffff]", " ", str(value))
    text = re.sub(r"(?i)pinbridge_epro2_[\w.-]*|pb-[0-9a-f]{32}", "[临时目录]", text)
    text = _sanitize_text(text)
    return re.sub(r"(?i)file://\S*|[a-z]:[/\\]\S*|\\\\\S*|(?<![\w/<])/(?!\s)[^\s]+",
                  "[路径]", text)


def _parameters(power, signal, clearance):
    return dict(min_power_mil=validate_min_power_mil(power),
                min_signal_mil=validate_min_signal_mil(signal),
                clearance_mil=validate_clearance_mil(clearance))


@contextmanager
def _workspace():
    # Python 3.13+ creates Windows temp dirs with a private ACL which can
    # exclude the restricted process itself. Inherit the temp parent's ACL.
    if os.name != "nt":
        with tempfile.TemporaryDirectory() as directory:
            yield Path(directory)
        return
    stage = Path(tempfile.gettempdir()) / ("pb-" + uuid4().hex)
    stage.mkdir(mode=0o777)
    try:
        yield stage
    finally:
        shutil.rmtree(stage)


def _extract_eprj3_zip(archive: zipfile.ZipFile, stage: Path) -> Path:
    """Safely extract a plain .zip containing exactly one top-level or single-nested .eprj3 project."""
    infos = archive.infolist()
    if len(infos) > _MAX_PLAIN_ZIP_ENTRIES:
        raise ValueError("普通 ZIP 归档成员数超过安全上限")

    loader._validate_raw_zip_names(archive, infos)
    seen_names: set[str] = set()
    eprj3_candidates: list[list[str]] = []
    entries: list[tuple[zipfile.ZipInfo, list[str]]] = []
    total_declared = 0

    for info in infos:
        loader._validate_zip_entry_name(info.filename)
        unix_mode = info.external_attr >> 16
        if (stat.S_ISLNK(unix_mode) or stat.S_ISFIFO(unix_mode) or stat.S_ISCHR(unix_mode)
                or stat.S_ISBLK(unix_mode) or stat.S_ISSOCK(unix_mode)):
            raise ValueError("普通 ZIP 归档包含非法链接或特殊文件条目，已拒绝解包")
        if info.flag_bits & 0x1:
            raise ValueError("普通 ZIP 归档已加密，暂不支持直接解包")

        parts = [p for p in info.filename.replace("\\", "/").split("/") if p not in ("", ".")]
        if not parts or parts[0].lower() == "__macosx":
            continue
        key = "/".join(parts).lower()
        if key in seen_names:
            raise ValueError("普通 ZIP 归档包含重复路径条目")
        seen_names.add(key)

        if info.is_dir():
            continue

        uncompressed = int(info.file_size or 0)
        compressed = int(info.compress_size or 0)
        total_declared += uncompressed
        if uncompressed > _MAX_PLAIN_ZIP_BYTES or total_declared > _MAX_PLAIN_ZIP_BYTES:
            raise ValueError("普通 ZIP 归档解压体积超过安全上限")
        if uncompressed >= loader._RATIO_CHECK_MIN_UNCOMPRESSED_BYTES:
            if compressed <= 0 or (uncompressed / float(compressed)) > loader.MAX_EPRO2_COMPRESSION_RATIO:
                raise ValueError("普通 ZIP 归档压缩比异常，已拒绝解包")

        if parts[-1].lower().endswith(".eprj3"):
            eprj3_candidates.append(parts)
        entries.append((info, parts))

    if len(eprj3_candidates) != 1 or len(eprj3_candidates[0]) not in (1, 2):
        raise ValueError("普通 ZIP 归档既非 .epro2 工程包，也不包含唯一的顶层或单层 .eprj3 工程索引")

    extract_root = stage / "project"
    extract_root.mkdir(parents=True, exist_ok=True)
    extract_resolved = extract_root.resolve()
    total_written = 0

    for info, parts in entries:
        remaining = _MAX_PLAIN_ZIP_BYTES - total_written
        if remaining < 0:
            raise ValueError("普通 ZIP 归档解压体积超过安全上限")
        data = loader._read_zip_member_bounded(archive, info, remaining)
        total_written += len(data)
        dest = (extract_root / Path(*parts)).resolve()
        try:
            dest.relative_to(extract_resolved)
        except ValueError as exc:
            raise ValueError("普通 ZIP 归档条目试图越界写入，已拒绝解包") from exc
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    eprj3_parts = eprj3_candidates[0]
    return extract_root if len(eprj3_parts) == 1 else extract_root / eprj3_parts[0]


@contextmanager
def _project(path: Path):
    if path.is_dir() or path.suffix.lower() not in _ARCHIVES:
        yield path
        return

    # Cross-platform unified validation and bounded extraction stage.
    if path.stat().st_size > loader.MAX_EPRO2_ARCHIVE_BYTES:
        raise ValueError("工程包超过大小限制")
    suffix = path.suffix.lower()
    meta: dict[str, Any] = {}
    if suffix == ".epru":
        try:
            stream = path.read_text("utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            raise ValueError("工程数据流编码或读取失败") from exc
        with _workspace() as stage:
            root = stage / "project"
            loader.unpack_epru_text_to_eprj3_dir(stream, root, project_meta_override=meta,
                                                 default_name=path.stem)
            yield root
        return

    try:
        archive = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, EOFError, OSError, struct.error) as exc:
        raise ValueError("工程压缩包损坏或格式无效") from exc
    with archive:
        try:
            data, info = loader._validate_epro2_archive(archive)
        except loader.Epro2FormatError as exc:
            if suffix == ".zip" and exc.code == "EPRO2_MISSING_EPRU":
                with _workspace() as stage:
                    yield _extract_eprj3_zip(archive, stage)
                return
            raise
        stream = loader._read_zip_member_bounded(
            archive, data, loader.MAX_EPRO2_SINGLE_FILE_BYTES).decode("utf-8")
        if info:
            value = loader._load_json(loader._read_zip_member_bounded(
                archive, info, 4 * 1024 * 1024).decode("utf-8"))
            if isinstance(value, dict):
                meta = value
    with _workspace() as stage:
        root = stage / "project"
        loader.unpack_epru_text_to_eprj3_dir(stream, root, project_meta_override=meta,
                                             default_name=path.stem)
        yield root


def _guard_destination(path: Path) -> None:
    _guard_output_path(path)
    # Discover the owning project even for a deserialized ledger, without
    # persisting private absolute paths. Only inspect immediate index names.
    for parent in path.resolve().parents:
        if parent.suffix.lower() == ".eprj3" or any(
                p.is_file() for p in parent.glob("*.[eE][pP][rR][jJ]3")):
            raise PermissionError("请将报告输出到原工程目录外")


def _names(values):
    if not isinstance(values, (tuple, list)):
        values = [values]
    return sorted(set(filter(None, map(_clean, values))))


def _normalize(item, severity):
    if not isinstance(item, dict):
        raise ValueError("无效的返工项")
    return dict(severity=severity, code=_clean(item.get("code") or "UNKNOWN"),
                targets=_names(item.get("targets")), sheet=_clean(item.get("sheet")),
                side=_clean(item.get("side")), components=_names(item.get("components")),
                nets=_names(item.get("nets") or item.get("net")),
                message_zh=_clean(item.get("message_zh") or item.get("message")),
                fix_hint_zh=_clean(item.get("fix_hint_zh")))


def _saved(path):
    payload = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("快照必须为 JSON 对象")
    brief = payload.get("repair_brief")
    if not (isinstance(brief, dict) and all(isinstance(brief.get(k), list)
                                           for k in ("p0_blockers", "p1_warnings"))):
        keys = ("diagnostics", "layout_check", "project_health")
        if not any(isinstance(payload.get(k), dict) for k in keys):
            raise ValueError("JSON 缺少分析结构")
        try:
            brief = build_repair_brief(payload, layout_check=payload.get("layout_check"))
        except (AttributeError, TypeError, KeyError) as exc:
            raise ValueError("JSON 分析结构无效") from exc
    compact = payload.get("compact")
    if not isinstance(compact, (dict, list)):
        compact = {k: payload[k] for k in ("project_name", "mcu", "component_count", "net_count",
                                           "diagnostics", "layout_check", "project_health",
                                           "repair_brief") if k in payload}
    return payload.get("project_name") or brief.get("project_name"), brief, compact


def _inspect(path, parameters):
    from .cli import _compact_analyze_payload

    with _project(path) as project:
        analysis = analyze_project(project, include_layout_preview=False, include_review_summary=True)
        l4 = evaluate_l4_pin_constraints(analysis.get("mcu"))
        analysis.update(l4_constraints=l4, l4_summary=build_l4_summary(l4))
        pcb = None
        if analysis.get("has_pcb") and not analysis.get("pcb_skipped"):
            with _workspace() as stage:
                pcb = inspect_and_render_pcb_layout(project, stage, analysis=analysis, **parameters)
        brief = build_repair_brief(analysis, layout_check=pcb)
        return analysis["project_name"], brief, _compact_analyze_payload(analysis)


def _indexed(snapshot):
    occurrences = Counter()
    result = {}
    for item in snapshot["p0_items"] + snapshot["p1_items"]:
        key = (item["severity"], item["code"], tuple(item["targets"]), item["sheet"] or item["side"])
        result[key, occurrences[key]] = item
        occurrences[key] += 1
    return result


def _transition(prev, curr):
    old, new = _indexed(prev), _indexed(curr)
    introduced = [item for key, item in new.items() if key not in old]
    return dict(from_index=prev["index"], to_index=curr["index"],
                from_label=prev["label"], to_label=curr["label"],
                p0_delta=curr["p0_count"] - prev["p0_count"],
                p1_delta=curr["p1_count"] - prev["p1_count"],
                total_delta=curr["total_issues"] - prev["total_issues"],
                resolved=[item for key, item in old.items() if key not in new],
                introduced=introduced, persisted=[item for key, item in new.items() if key in old],
                has_regression=bool(introduced))


def analyze_convergence(snapshots, *, min_power_mil=DEFAULT_MIN_POWER_MIL, min_signal_mil=None,
                        clearance_mil=DEFAULT_CLEARANCE_MIL, labels=None) -> dict[str, Any]:
    """Compare ordered snapshots, retaining multiplicity even for identical findings."""
    parameters = _parameters(min_power_mil, min_signal_mil, clearance_mil)
    unordered = (str, bytes, dict, set, frozenset)
    if isinstance(snapshots, unordered) or isinstance(labels, unordered):
        raise ValueError("请提供快照和标签序列")
    try:
        paths = list(snapshots)
        labels = list(labels) if labels is not None else [None] * len(paths)
    except TypeError as exc:
        raise ValueError("快照和标签必须是序列") from exc
    if len(paths) < 2 or len(labels) != len(paths):
        raise ValueError("至少需要两个快照，标签须与快照一一对应")
    rows = []
    project_name = ""
    for index, (raw, label) in enumerate(zip(paths, labels), 1):
        if not isinstance(raw, (str, Path)) or not str(raw).strip():
            raise ValueError("快照路径无效")
        path = Path(raw)
        suffix = path.suffix.lower()
        if path.is_dir():
            kind = "project"
        elif path.is_file() and suffix in _ARCHIVES | {".eprj3", ".json"}:
            kind = "archive" if suffix in _ARCHIVES else "json" if suffix == ".json" else "project"
        else:
            raise ValueError(f"第 {index} 轮快照不存在或格式不支持")
        if label is not None and not isinstance(label, str):
            raise ValueError("标签必须为文字")
        start = time.perf_counter()
        name, brief, compact = _saved(path) if kind == "json" else _inspect(path, parameters)
        project_name = project_name or (_clean(_safe_basename(str(name))) if name else "")
        rows.append(_snapshot_row(brief, compact, index=index, label=label or path.stem,
                                  kind=kind, elapsed_ms=(time.perf_counter() - start) * 1000))
    return _build_ledger(project_name, rows, parameters)


def _snapshot_row(brief, compact, *, index, label, kind, elapsed_ms):
    p0 = [_normalize(item, "P0") for item in brief["p0_blockers"]]
    p1 = [_normalize(item, "P1") for item in brief["p1_warnings"]]
    size = len(json.dumps(compact, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return dict(index=index, label=_clean(label) or f"R{index}", source_kind=kind,
                p0_count=len(p0), p1_count=len(p1), total_issues=len(p0) + len(p1),
                status="blocked" if p0 else "warning_only" if p1 else "pass",
                ready_for_firmware=not p0 and brief.get("ready_for_firmware") is True,
                compact_bytes=size, elapsed_ms=round(elapsed_ms, 3), p0_items=p0, p1_items=p1)


def _build_ledger(project_name, rows, parameters, *, standalone=True):
    steps = [_transition(a, b) for a, b in zip(rows, rows[1:])]
    summary = dict(initial_p0=rows[0]["p0_count"], initial_p1=rows[0]["p1_count"],
                   final_p0=rows[-1]["p0_count"], final_p1=rows[-1]["p1_count"],
                   peak_p0=max(r["p0_count"] for r in rows), peak_p1=max(r["p1_count"] for r in rows),
                   total_resolved=sum(len(t["resolved"]) for t in steps),
                   total_introduced=sum(len(t["introduced"]) for t in steps),
                   regression_rounds=[t["to_index"] for t in steps if t["has_regression"]],
                   total_elapsed_ms=round(sum(r["elapsed_ms"] for r in rows), 3))
    report = dict(schema_version="1.0", project_name=project_name or "未命名工程",
                  snapshot_count=len(rows), parameters=parameters, snapshots=rows, transitions=steps,
                  summary=summary, converged=rows[-1]["total_issues"] == 0, disclaimer_zh=_DISCLAIMER)
    report["markdown"] = render_convergence_markdown(report)
    report["svg"] = render_convergence_svg(report, standalone=standalone)
    return report


def _char_visual_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _text_visual_width(text: str) -> int:
    return sum(_char_visual_width(ch) for ch in text)


def _truncate_visual(text: str, max_units: int) -> str:
    if _text_visual_width(text) <= max_units:
        return text
    budget = max(0, max_units - 2)
    out: list[str] = []
    used = 0
    for ch in text:
        w = _char_visual_width(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def _wrap_svg_label(raw: Any, max_units: int = 13) -> list[str]:
    label = re.sub(r"[^\w .+\-]", "", _clean(raw))
    label = re.sub(r"\s+", " ", label).strip()
    label = re.sub(r"nan|infinity", "…", label, flags=re.I)
    if not label:
        return [""]
    if _text_visual_width(label) <= max_units:
        return [label]

    space_positions = [idx for idx, ch in enumerate(label) if ch == " "]
    best_balanced: tuple[int, str, str] | None = None
    best_left_fit: tuple[int, str, str] | None = None
    for idx in space_positions:
        left = label[:idx].rstrip()
        right = label[idx + 1:].lstrip()
        if not left or not right:
            continue
        lw = _text_visual_width(left)
        rw = _text_visual_width(right)
        if lw <= max_units and rw <= max_units:
            diff = abs(lw - rw)
            if best_balanced is None or diff < best_balanced[0]:
                best_balanced = (diff, left, right)
        elif max_units // 2 <= lw <= max_units:
            if best_left_fit is None or idx > best_left_fit[0]:
                best_left_fit = (idx, left, right)

    if best_balanced is not None:
        lines = [best_balanced[1], best_balanced[2]]
    elif best_left_fit is not None:
        lines = [best_left_fit[1], _truncate_visual(best_left_fit[2], max_units)]
    else:
        first: list[str] = []
        used = 0
        split_at = 0
        for i, ch in enumerate(label):
            w = _char_visual_width(ch)
            if first and used + w > max_units:
                break
            first.append(ch)
            used += w
            split_at = i + 1
        line1 = "".join(first).rstrip()
        rest = label[split_at:].lstrip()
        lines = [line1, _truncate_visual(rest, max_units)] if rest else [line1]

    return [re.sub(r"nan|infinity", "…", line, flags=re.I) for line in lines]


def render_convergence_svg(report, *, standalone=True) -> str:
    """Reserve separate lanes for annotations, totals, counts and round labels."""
    rows = report["snapshots"]
    width = max(860, 100 + len(rows) * 154)
    peak = max(1, max(r["total_issues"] for r in rows))
    ns = ' xmlns="http://www.w3.org/2000/svg"' if standalone else ""
    svg = [f'<svg{ns} role="img" aria-label="返工收敛趋势" viewBox="0 0 {width} 382" '
           'font-family="monospace" font-size="13" text-anchor="middle">',
           f'<rect width="{width}" height="382" rx="16" fill="#0b1020"/>']
    red, gold, cyan, white = "#ff5d6c", "#f5a623", "#38bdf8", "#e2e8f0"

    def text(x, y, value, color=white):
        svg.append(f'<text x="{x}" y="{y}" fill="{color}">{escape(str(value))}</text>')

    for x, color, title in ((60, red, "P0"), (144, gold, "P1"), (246, cyan, "TOTAL")):
        svg.append(f'<circle cx="{x-30}" cy="32" r="5" fill="{color}"/>')
        text(x, 37, title, color)
    last = rows[-1]
    closed = not last["total_issues"]
    color = "#34d399" if closed else red
    svg.append(f'<rect x="{width-338}" y="14" width="310" height="36" rx="18" '
               f'fill="#111827" stroke="{color}"/>')
    state = "CONVERGED" if closed else "OPEN"
    text(width-183, 37, f'{state} · P0={last["p0_count"]} P1={last["p1_count"]}', color)
    for tick in range(5):
        y = 260 - tick * 37
        svg.append(f'<path d="M48 {y}H{width-32}" stroke="#24314a"/>')
    text(24, 117, peak, "#94a3b8")
    text(24, 265, 0, "#94a3b8")
    regressions = {t["to_index"]: len(t["introduced"]) for t in report["transitions"]}
    points = []
    for i, row in enumerate(rows, 1):
        x = round(60 + (width-100) * (i-.5) / len(rows))
        if regressions.get(i):
            text(x, 78, f"+{regressions[i]} 回归", red)
        total = row["total_issues"]
        y = 260 - round(148 * total / peak)
        points.append(f"{x},{y}")
        text(x, y-11, total, cyan)
        for dx, count, color in ((-32, row["p0_count"], red), (32, row["p1_count"], gold)):
            height = round(148 * count / peak)
            svg.append(f'<rect x="{x+dx-15}" y="{260-height}" width="30" height="{height}" '
                       f'rx="3" fill="{color}" opacity=".83"/>')
            text(x + dx, 284, count, color)
        text(x, 311, f"R{i}")
        lines = _wrap_svg_label(row["label"], max_units=13)
        if len(lines) == 1:
            text(x, 336, lines[0], "#a5b4cc")
        else:
            svg.append(
                f'<text x="{x}" y="334" fill="#a5b4cc">'
                f'<tspan x="{x}" dy="0">{escape(lines[0])}</tspan>'
                f'<tspan x="{x}" dy="18">{escape(lines[1])}</tspan>'
                f'</text>'
            )
    svg.append(f'<polyline points="{" ".join(points)}" fill="none" stroke="{cyan}" '
               'stroke-width="2.5" stroke-dasharray="6 4"/>')
    for point in points:
        x, y = point.split(",")
        svg.append(f'<circle cx="{x}" cy="{y}" r="4" fill="{cyan}"/>')
    return "\n".join(svg + ["</svg>", ""])


def render_convergence_markdown(report) -> str:
    def cell(value):
        return escape(_clean(value)).replace("|", "&#124;").replace("[", "&#91;")

    status = "已收敛" if report["converged"] else "未收敛"
    lines = [f'# {cell(report["project_name"])} · 返工收敛账本', "", f"**{status}**", "",
             f"> {_DISCLAIMER}", "", "| 轮次 | 标签 | P0 | P1 | 合计 | 紧凑字节 | 耗时 ms |",
             "|---|---|---:|---:|---:|---:|---:|"]
    for r in report["snapshots"]:
        lines.append(f'| R{r["index"]} | {cell(r["label"])} | {r["p0_count"]} | {r["p1_count"]} '
                     f'| {r["total_issues"]} | {r["compact_bytes"]} | {r["elapsed_ms"]} |')
    for t in report["transitions"]:
        lines.extend(("", f'## R{t["from_index"]} → R{t["to_index"]} '
                      f'· 已解决 {len(t["resolved"])} · 新增 {len(t["introduced"])} '
                      f'· 持续 {len(t["persisted"])}' + (" · 回归" if t["has_regression"] else ""), ""))
        for key, title in (("introduced", "新增"), ("resolved", "解决"), ("persisted", "持续")):
            for item in t[key]:
                location = " ".join(item["targets"] + [item["sheet"], item["side"]])
                lines.append(f'- {title} · {item["severity"]} {cell(item["code"])} '
                             f'{cell(location)} · {cell(item["message_zh"])}')
    return "\n".join(lines) + "\n"


def write_convergence_artifacts(report, out_dir) -> dict[str, Any]:
    root = Path(out_dir)
    data = {"convergence.json": json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            "convergence.md": report["markdown"], "convergence.svg": report["svg"]}
    for name in data:
        _guard_destination(root / name)
    for name, content in data.items():
        _atomic_write_text(root / name, content.replace("\r\n", "\n").encode("utf-8"))
    return dict(ok=True, files=list(data), snapshot_count=report["snapshot_count"],
                converged=report["converged"])
