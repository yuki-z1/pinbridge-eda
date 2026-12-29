"""In-memory, per-project workbench history and offline signoff downloads."""
from __future__ import annotations

from copy import deepcopy
from threading import Lock

from pinbridge_eda.convergence import (
    _build_ledger, _check_meta, _clean, _parameters, _snapshot_row, analyze_convergence, render_convergence_svg,
)
from pinbridge_eda.html_report import build_html_report
from pinbridge_eda.pin_overrides import normalize_project_key
from pinbridge_eda.repair_brief import _safe_basename, build_repair_brief
from .environment import _slugify, validate_project_path

_SESSION_SNAPSHOTS: dict[str, list[dict]] = {}
_LOCK = Lock()


def record_analysis_snapshot(project_path, analysis_payload, *, layout_check=None, elapsed_ms=0.0):
    from pinbridge_eda.cli import _compact_analyze_payload

    key = normalize_project_key(project_path)
    if not key:
        raise ValueError("请指定工程路径")
    analysis = analysis_payload.get("analysis", analysis_payload)
    if layout_check is None:
        layout_check = analysis_payload.get("layout_check")
    brief = analysis_payload.get("repair_brief") or build_repair_brief(analysis, layout_check=layout_check)
    name = _clean(_safe_basename(analysis.get("project_name") or "未命名工程"))
    row = _snapshot_row(brief, _compact_analyze_payload(analysis), index=0, label=name,
                        kind="session", elapsed_ms=elapsed_ms,
                        check_meta=_check_meta({**analysis, **analysis_payload}, brief, layout_check=layout_check))
    with _LOCK:
        history = _SESSION_SNAPSHOTS.setdefault(key, [])
        history.append(row)
        del history[:-12]
        # Keep the visible window numbered consistently with the SVG and Markdown.
        for index, entry in enumerate(history, 1):
            entry["index"] = index


def clear_session_snapshots(project_path=None):
    with _LOCK:
        if project_path is None:
            _SESSION_SNAPSHOTS.clear()
        else:
            _SESSION_SNAPSHOTS.pop(normalize_project_key(project_path), None)


def get_session_convergence(project_path="", *, snapshots=None, min_power_mil=None,
                            min_signal_mil=None, clearance_mil=None):
    params = _parameters(min_power_mil, min_signal_mil, clearance_mil)
    if snapshots is not None:
        if not isinstance(snapshots, (list, tuple)) or len(snapshots) < 2:
            raise ValueError("请提供至少两个快照路径")
        report = analyze_convergence(snapshots, **params)
        report["svg"] = render_convergence_svg(report, standalone=False)
    else:
        key = normalize_project_key(project_path)
        with _LOCK:
            rows = deepcopy(_SESSION_SNAPSHOTS.get(key, []))
        if len(rows) < 2:
            return dict(ok=True, available=False, snapshot_count=len(rows),
                        message="至少需要 2 次体检记录才能生成收敛轨迹")
        report = _build_ledger(rows[-1]["label"], rows, params, standalone=False)
    return dict(report, ok=True, available=True)


def export_html_report_for_web(project_path, *, mcu_designator=None, board=None, min_power_mil=None,
                               min_signal_mil=None, clearance_mil=None) -> tuple[str, bytes]:
    if not all(value is None or isinstance(value, str) for value in (board, mcu_designator)):
        raise ValueError("板名和主控位号必须为文本")
    try:
        project = validate_project_path(str(project_path or ""))
    except FileNotFoundError as exc:
        raise ValueError("指定工程不存在") from exc
    result = build_html_report(project, mcu_designator=mcu_designator, board=board,
                               **_parameters(min_power_mil, min_signal_mil, clearance_mil))
    slug = _slugify(result["project_name"]).strip("._-")[:100] or "project"
    return f"{slug}_signoff_report.html", result["html"].encode("utf-8")
