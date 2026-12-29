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
from collections import Counter, defaultdict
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
from .topology_engine import analyze_project, build_project_topology, parse_eprj3_project

_ARCHIVES = {".epro2", ".epru", ".zip"}
_MAX_PLAIN_ZIP_ENTRIES = 512
_MAX_PLAIN_ZIP_BYTES = loader.MAX_EPRO2_ARCHIVE_BYTES
_THRESHOLDS = {
    "clearance_mil": ("PCB_CLEARANCE_RISK", "PCB_NPTH_COPPER_INTRUSION"),
    "min_power_mil": ("PCB_POWER_TRACE_THIN",),
    "min_signal_mil": ("PCB_SIGNAL_TRACE_THIN",),
}
_PCB_DEEP_CODES = {"PCB_EDGE_CLEARANCE", "PCB_DECOUPLING_TOO_FAR", "PCB_CRYSTAL_TOO_FAR",
                   "PCB_UNROUTED_NET", "PCB_DRILL_RING_RISK"}.union(*_THRESHOLDS.values())
_PCB_LAYOUT_CODES = {"PCB_COMPONENT_OVERLAP_SUSPECT", "PCB_SILKSCREEN_ON_PAD", "PCB_SILKSCREEN_OVERLAP"}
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


def _nc(name):
    return bool(re.search(r"(?i)(?:^|_)(?:NC|DNC)$|^(?:NC|DNC)_|^N\.C\.$", name))


def _endpoint(pin, ref=""):
    if isinstance(pin, str):
        # Compact peers are formatted as R1(value).1:pin_name.
        match = re.fullmatch(r"([^(.]+)(?:\(.*\))?\.([^:]+)(?::.*)?", pin)
        return _clean(".".join(match.groups())) if match else ""
    if not isinstance(pin, dict) or pin.get("no_connect"):
        return ""
    ref = _clean(pin.get("designator") or ref)
    number = _clean(pin.get("pin_num", pin.get("num")))
    return f"{ref}.{number}" if ref and number else ""


def _topology_summary(data):
    """Omit unavailable dimensions. Empty lists are evidence of an actual empty set."""
    if not isinstance(data, dict):
        return {}
    saved = data.get("topology_summary")
    saved = saved if isinstance(saved, dict) else {}
    result = {}
    mcu = data.get("mcu")
    mcu = mcu if isinstance(mcu, dict) else {}
    for field in ("designator", "name"):
        key = "mcu_" + field
        if key in saved or field in mcu or ("mcu" in data and data["mcu"] is None):
            result[key] = _clean(saved.get(key, mcu.get(field)))
    components = data.get("components")
    if isinstance(saved.get("component_designators"), list):
        result["component_designators"] = _names(saved["component_designators"])
    elif isinstance(components, (list, dict)):
        parts = components.values() if isinstance(components, dict) else components
        result["component_designators"] = _names([c.get("designator") if isinstance(c, dict) else c
                                                   for c in parts])

    nets = {}
    pins = mcu.get("pins")
    if isinstance(pins, list):
        connected, signals = set(), set()
        for pin in pins:
            if not isinstance(pin, dict):
                continue
            net = _clean(pin.get("net")).strip()
            number = _clean(pin.get("pin_num", pin.get("pin_name")))
            role = pin.get("role")
            if (not net or not number or _nc(net) or _nc(_clean(pin.get("pin_name")))
                    or role in ("UNCONNECTED", "NC", "DNC") or pin.get("no_connect")):
                continue
            connected.add(number)
            if role != "POWER":
                signals.add(number)
            if role == "POWER" and data.get("compact") is True:
                continue  # Compact power pins omit peers.
            eps = nets.setdefault(net, set())
            eps.add(_endpoint(pin, result.get("mcu_designator")))
            if isinstance(pin.get("peers"), list):
                eps.update(_endpoint(p) for p in pin["peers"])
        result.update(mcu_connected_pins=sorted(connected), effective_signal_count=len(signals))
        result["endpoint_scope"] = "mcu"
    if isinstance(saved.get("mcu_connected_pins"), list):
        result["mcu_connected_pins"] = _names(saved["mcu_connected_pins"])
    count = saved.get("effective_signal_count")
    if type(count) is int and count >= 0:
        result["effective_signal_count"] = count

    raw = saved.get("net_endpoints", data.get("nets"))
    if isinstance(raw, (dict, list)):
        entries = raw.items() if isinstance(raw, dict) else (
            (n.get("name"), n) for n in raw if isinstance(n, dict))
        nets = {}
        result["endpoint_scope"] = "mcu" if saved.get("endpoint_scope") == "mcu" else "full"
        for name, entry in entries:
            if isinstance(entry, dict):
                if entry.get("auto"):
                    continue
                entry = entry.get("pins")
            if isinstance(entry, list):
                nets[_clean(name)] = {_endpoint(p) for p in entry}
    if "endpoint_scope" in result:
        result["net_endpoints"] = {n: sorted(eps - {""}) for n, eps in nets.items()
                                   if n and not _nc(n) and not re.search(r"(?:^|:)N\$\d+$", n) and eps - {""}}
    return result


def _net_changes(old_nets, new_nets):
    current = {n: set(eps) for n, eps in new_nets.items()}
    renamed_to, target_sources = {}, defaultdict(list)
    for name, endpoints in sorted(old_nets.items()):
        previous = set(endpoints)
        if previous <= current.get(name, set()):
            target_sources[name].append(name)
            continue
        matches = sorted(n for n, eps in current.items() if previous <= eps)
        if not matches:
            yield dict(kind="net_endpoint_lost", net=name, endpoints=endpoints,
                       message=f"{name} 原端点未完整保留：" + "、".join(endpoints))
            continue
        renamed_to[name] = matches
        for target in matches:
            target_sources[target].append(name)

    for name, matches in renamed_to.items():
        for target in matches:
            if name not in current and target not in old_nets:
                continue
            if name in renamed_to.get(target, ()):
                if name < target:
                    yield dict(kind="net_mapping_swapped", nets=[name, target],
                               message=f"网络映射互换：{name} ↔ {target}（原端点集合已对调，请核对引脚与固件定义）")
            else:
                yield dict(kind="net_mapping_rebound", net=name, target_net=target, endpoints=old_nets[name],
                           message=f"网络名复用：{name} 的原端点现接至 {target}，请核对引脚与固件定义。")
    for target, sources in target_sources.items():
        if len(sources) >= 2 and any(set(old_nets[a]).isdisjoint(old_nets[b])
                                     for i, a in enumerate(sources) for b in sources[i+1:]):
            yield dict(kind="nets_merged", nets=sources, target_net=target,
                       message=f"网络合并：{'、'.join(sources)} 汇入 {target}，请核对连接。")


def _functional_changes(old, new):
    changes = []
    common = old.keys() & new.keys()
    identity = [k for k in ("mcu_designator", "mcu_name") if k in common and old[k] != new[k]]
    if identity:
        changes.append(dict(kind="mcu_changed", message="主控变更：" + "，".join(
            f"{old[k]} → {new[k]}" for k in identity)))
    for field, kind, label in (("component_designators", "removed_components", "消失的器件"),
                               ("mcu_connected_pins", "disconnected_mcu_pins", "主控失去连接的脚位")):
        if field in common:
            missing = sorted(set(old[field]) - set(new[field]))
            if missing:
                changes.append(dict(kind=kind, items=missing, message=label + "：" + "、".join(missing)))
    if "net_endpoints" in common and old.get("endpoint_scope") == new.get("endpoint_scope"):
        changes.extend(_net_changes(old["net_endpoints"], new["net_endpoints"]))
    if "effective_signal_count" in common:
        before, after = old["effective_signal_count"], new["effective_signal_count"]
        if after < before:
            changes.append(dict(kind="signal_count_decreased", message=f"有效信号脚减少：{before} → {after}"))
    return changes


def _check_meta(payload, brief, *, layout_check=None, parameters=None):
    """Keep missing evidence distinct from an explicitly skipped check."""
    payload = payload if isinstance(payload, dict) else {}
    if layout_check is None:
        layout_check = payload.get("layout_check")
    layout = layout_check if isinstance(layout_check, dict) else {}
    has_pcb = payload.get("has_pcb", layout.get("has_pcb"))
    meta = dict(has_pcb=has_pcb if isinstance(has_pcb, bool) else None,
                pcb_deep_checked=None, pcb_layout_checked=None, check_parameters={})
    if has_pcb is False:
        return meta
    status = next((states["pcb_deep_check"] for states in
                   (payload.get("check_statuses"), brief.get("check_statuses"))
                   if isinstance(states, dict) and "pcb_deep_check" in states), None)
    deep = layout.get("deep_check", payload.get("deep_check"))
    deep = deep if isinstance(deep, dict) else {}
    absent = ((layout_check is None and "layout_check" in payload)
              or layout.get("pcb_skipped") is True or payload.get("pcb_skipped") is True
              or layout.get("render_failed") is True)
    if absent or (has_pcb is True and not layout):
        meta["pcb_layout_checked"] = False
    elif isinstance(layout.get("issues"), list):
        meta["pcb_layout_checked"] = True
    if parameters is not None:
        meta.update(pcb_deep_checked=True, pcb_layout_checked=True)
    elif absent or status in ("SKIPPED", "UNAVAILABLE", "UNKNOWN") or deep.get("enabled") is False:
        meta["pcb_deep_checked"] = False
    elif deep.get("enabled") is True or isinstance(deep.get("issues"), list):
        meta["pcb_deep_checked"] = True
    elif has_pcb is True or layout:
        meta["pcb_deep_checked"] = False
    elif status in ("PASS", "FAIL"):
        meta["pcb_deep_checked"] = True
    if meta["pcb_deep_checked"] is not False:
        for source in (payload, payload.get("check_parameters"), layout, deep, parameters):
            if not isinstance(source, dict):
                continue
            for key in _THRESHOLDS:
                if key not in source:
                    continue
                value = source[key]
                if ((value is None and key == "min_signal_mil") or
                        (type(value) in (int, float) and 0 < value <= 100)):
                    meta["check_parameters"][key] = value
    return meta


def _saved(path):
    payload = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("快照必须为 JSON 对象")
    if isinstance(payload.get("analysis"), dict):
        payload = {**payload["analysis"], **payload}
    if isinstance(payload.get("compact"), dict):
        payload = {**payload["compact"], **payload}
    brief = payload.get("repair_brief")
    # A rebuilt brief supplies default SKIPPED states absent from legacy JSON.
    meta = _check_meta(payload, brief if isinstance(brief, dict) else {})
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
    return (payload.get("project_name") or brief.get("project_name"), brief, compact,
            _topology_summary(payload), meta)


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
        # The public analysis omits raw nets and non-MCU endpoints. Recover them
        # before the temporary project is released, without changing its JSON contract.
        topology = build_project_topology(parse_eprj3_project(project))
        summary = _topology_summary(dict(topology, mcu=analysis.get("mcu")))
        meta = _check_meta(analysis, brief, layout_check=pcb, parameters=parameters if pcb is not None else None)
        return analysis["project_name"], brief, _compact_analyze_payload(analysis), summary, meta


def _indexed(snapshot):
    occurrences = Counter()
    result = {}
    for item in snapshot["p0_items"] + snapshot["p1_items"]:
        key = (item["severity"], item["code"], tuple(item["targets"]), item["sheet"] or item["side"])
        result[key, occurrences[key]] = item
        occurrences[key] += 1
    return result


def _threshold_changes(before, after):
    groups = defaultdict(list)
    for key in _THRESHOLDS:
        if key not in before or key not in after or before[key] == after[key]:
            continue
        # Widths are positive. Disabled signal checking is the weakest standard.
        relaxed = (after[key] or 0) < (before[key] or 0)
        groups[relaxed].append(dict(parameter=key, previous=before[key], current=after[key]))
    for relaxed, changes in groups.items():
        detail = "，".join(f"{c['parameter']} {c['previous'] or '关闭'} → {c['current'] or '关闭'}"
                          for c in changes)
        message = (f"检查标准已放宽（{detail}），请核对告警减少是否源于降阈值而非实质修复。" if relaxed
                   else f"检查标准已收紧（{detail}），请核对新增告警。")
        yield dict(kind="threshold_relaxed" if relaxed else "threshold_tightened", changes=changes,
                   affected_codes=[code for c in changes for code in _THRESHOLDS[c["parameter"]]],
                   message=message)


def _transition(prev, curr):
    old, new = _indexed(prev), _indexed(curr)
    introduced = [item for key, item in new.items() if key not in old]
    skipped = set()
    if curr.get("pcb_deep_checked") is False:
        skipped.update(_PCB_DEEP_CODES)
    if curr.get("pcb_layout_checked") is False:
        skipped.update(_PCB_LAYOUT_CODES)
    resolved, unverified = [], []
    for key, item in old.items():
        if key not in new:
            (unverified if item["code"] in skipped else resolved).append(item)
    checks = list(_threshold_changes(prev.get("check_parameters", {}), curr.get("check_parameters", {})))
    if unverified or (prev.get("pcb_deep_checked") and curr.get("pcb_deep_checked") is False):
        checks.append(dict(kind="pcb_deep_check_skipped", skipped_count=len(unverified),
                           message=f"本轮跳过部分 PCB 检查，{len(unverified)} 项未复核，请按原范围复检。"))
    changes = _functional_changes(prev.get("topology_summary", {}), curr.get("topology_summary", {}))
    return dict(functional_changes=changes, has_functional_regression=bool(changes),
                check_changes=checks, has_check_standard_change=bool(checks),
                has_threshold_relaxation=any(c["kind"] == "threshold_relaxed" for c in checks),
                from_index=prev["index"], to_index=curr["index"],
                from_label=prev["label"], to_label=curr["label"],
                p0_delta=curr["p0_count"] - prev["p0_count"],
                p1_delta=curr["p1_count"] - prev["p1_count"],
                total_delta=curr["total_issues"] - prev["total_issues"],
                resolved=resolved, unverified=unverified,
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
        name, brief, compact, topology, meta = _saved(path) if kind == "json" else _inspect(path, parameters)
        project_name = project_name or (_clean(_safe_basename(str(name))) if name else "")
        rows.append(_snapshot_row(brief, compact, topology=topology, index=index, label=label or path.stem,
                                  kind=kind, check_meta=meta, elapsed_ms=(time.perf_counter() - start) * 1000))
    return _build_ledger(project_name, rows, parameters)


def _snapshot_row(brief, compact, *, index, label, kind, elapsed_ms, topology=None, check_meta=None):
    p0 = [_normalize(item, "P0") for item in brief["p0_blockers"]]
    p1 = [_normalize(item, "P1") for item in brief["p1_warnings"]]
    size = len(json.dumps(compact, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return dict(index=index, label=_clean(label) or f"R{index}", source_kind=kind,
                p0_count=len(p0), p1_count=len(p1), total_issues=len(p0) + len(p1),
                status="blocked" if p0 else "warning_only" if p1 else "pass",
                ready_for_firmware=not p0 and brief.get("ready_for_firmware") is True,
                topology_summary=topology if topology is not None else _topology_summary(compact),
                compact_bytes=size, elapsed_ms=round(elapsed_ms, 3), p0_items=p0, p1_items=p1,
                **(check_meta if check_meta is not None else _check_meta(compact, brief)))


def _pending_rechecks(rows, steps):
    """Remember skipped scopes and the strictest still-unresolved threshold per rule."""
    pending, required, relaxed = set(), {}, set()
    seen_deep = False
    for i, row in enumerate(rows):
        if i:
            for item in steps[i-1]["unverified"]:
                pending.add("pcb_deep_checked" if item["code"] in _PCB_DEEP_CODES else "pcb_layout_checked")
        if row.get("pcb_deep_checked"):
            seen_deep = True
        elif seen_deep and row.get("pcb_deep_checked") is False:
            pending.add("pcb_deep_checked")
        pending = {key for key in pending if not row.get(key)}
        codes = {item["code"] for item in row["p0_items"] + row["p1_items"]}
        for key, threshold in row.get("check_parameters", {}).items():
            for code in _THRESHOLDS[key]:
                if (threshold or 0) < required.get(code, 0):
                    relaxed.add(code)
                    continue
                relaxed.discard(code)
                if code in codes and threshold:
                    required[code] = threshold
                else:
                    required.pop(code, None)
    return bool(pending or relaxed)


def _build_ledger(project_name, rows, parameters, *, standalone=True):
    steps = [_transition(a, b) for a, b in zip(rows, rows[1:])]
    summary = dict(initial_p0=rows[0]["p0_count"], initial_p1=rows[0]["p1_count"],
                   final_p0=rows[-1]["p0_count"], final_p1=rows[-1]["p1_count"],
                   peak_p0=max(r["p0_count"] for r in rows), peak_p1=max(r["p1_count"] for r in rows),
                   total_resolved=sum(len(t["resolved"]) for t in steps),
                   total_unverified=sum(len(t["unverified"]) for t in steps),
                   has_check_standard_change=any(t["has_check_standard_change"] for t in steps),
                   standard_changed_rounds=[t["to_index"] for t in steps if t["has_check_standard_change"]],
                   unverified_rounds=[t["to_index"] for t in steps if t["unverified"]],
                   total_introduced=sum(len(t["introduced"]) for t in steps),
                   regression_rounds=[t["to_index"] for t in steps if t["has_regression"]],
                   total_elapsed_ms=round(sum(r["elapsed_ms"] for r in rows), 3))
    report = dict(schema_version="1.0", project_name=project_name or "未命名工程",
                  snapshot_count=len(rows), parameters=parameters, snapshots=rows, transitions=steps,
                  summary=summary, converged=not rows[-1]["total_issues"] and not _pending_rechecks(rows, steps),
                  disclaimer_zh=_DISCLAIMER)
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
    annotations = defaultdict(list)
    for step in report["transitions"]:
        index = step["to_index"]
        if step.get("has_functional_regression"):
            annotations[index].append("功能变化")
        if step.get("has_check_standard_change"):
            annotations[index].append("标准变化")
        if step.get("unverified") or any(c["kind"] == "pcb_deep_check_skipped"
                                         for c in step.get("check_changes", [])):
            annotations[index].append("未复核")
    offset = 19 * (max([1, *map(len, annotations.values())]) - 1)
    peak = max(1, max(r["total_issues"] for r in rows))
    ns = ' xmlns="http://www.w3.org/2000/svg"' if standalone else ""
    svg = [f'<svg{ns} role="img" aria-label="返工收敛趋势" viewBox="0 0 {width} {382+offset}" '
           'font-family="monospace" font-size="13" text-anchor="middle">',
           f'<rect width="{width}" height="{382+offset}" rx="16" fill="#0b1020"/>']
    red, gold, cyan, white = "#ff5d6c", "#f5a623", "#38bdf8", "#e2e8f0"

    def text(x, y, value, color=white):
        svg.append(f'<text x="{x}" y="{y}" fill="{color}">{escape(str(value))}</text>')

    for x, color, title in ((60, red, "P0"), (144, gold, "P1"), (246, cyan, "TOTAL")):
        svg.append(f'<circle cx="{x-30}" cy="32" r="5" fill="{color}"/>')
        text(x, 37, title, color)
    last = rows[-1]
    closed = report.get("converged", not last["total_issues"])
    color = "#34d399" if closed else red
    svg.append(f'<rect x="{width-338}" y="14" width="310" height="36" rx="18" '
               f'fill="#111827" stroke="{color}"/>')
    state = "CONVERGED" if closed else "OPEN" if last["total_issues"] else "UNVERIFIED"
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
        if i in annotations:
            for j, note in enumerate(annotations[i]):
                text(x, 311 + 19*j, f"R{i} · {note}", gold)
        else:
            text(x, 311, f"R{i}")
        lines = _wrap_svg_label(row["label"], max_units=13)
        if len(lines) == 1:
            text(x, 336+offset, lines[0], "#a5b4cc")
        else:
            svg.append(
                f'<text x="{x}" y="{334+offset}" fill="#a5b4cc">'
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
        if t.get("check_changes"):
            lines.append("**检查范围 / 标准变化提醒**")
            lines.extend(f'- {cell(change["message"])}' for change in t["check_changes"])
        if t.get("has_functional_regression"):
            lines.append("**功能变化提醒，请核对设计意图（不计入 P0/P1）**")
            lines.extend(f'- {cell(change["message"])}' for change in t["functional_changes"])
        for key, title in (("introduced", "新增"), ("resolved", "解决"), ("persisted", "持续"),
                           ("unverified", "未复核（检查已跳过，禁判已解决）")):
            for item in t.get(key, []):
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
