"""Offline supervision. Only validated projects and in-memory JSON enter the core."""
import hashlib
import json
import os
import re
from pathlib import Path
from contextlib import ExitStack
from tempfile import NamedTemporaryFile
from threading import Lock

from ...agent_workflow import run_agent_gate
from ...check_status import CHECK_STATUSES, analysis_checks
from ...convergence import _guard_destination, _parameters
from ...evidence import _open_project_root, _workspace, compute_project_fingerprint, verify_evidence_binding
from ...firmware.storage_and_gate import _atomic_write_text
from ...pin_overrides import normalize_project_key
from ...l4_pin_constraints import evaluate_l4_pin_constraints
from ...requirements import evaluate_requirements, extract_requirements_draft, load_requirements
from ...pcb_layout import inspect_and_render_pcb_layout
from ...topology_engine import analyze_project
from ..storage import get_data_dir
from ._facade_deps import service_function
from .environment import validate_project_path

_LOCK = Lock()
_NOTICE = "离线门禁、需求核对与指纹一致均不能替代原厂数据手册、原生 ERC/DRC 或上电放行。"
_PROMPTS = (
    "在 Codex、Gemini 或 Claude Code 中按 S0 隔离、S1 验料、S2 原理图、S3 布局、S4 布线、S5 签核逐步复核。"
    "只读原工程，在工程外保存 req-init 草案并请我确认。各轮沿用同一运行目录，用 check-evidence 核对旧报告，"
    "只在 agent-gate 退出码为 0 时推进。逐项报告跳过检查、功能退化与已接受 P1。",
    "在工程外执行 pinbridge agent-gate <工程> --stage S2_SCH --run-dir outputs/run "
    "--native-report outputs/erc.json --requirements outputs/requirements.json --json。"
    "使用真实原生 ERC，缺证停下。读决策与理由，先处理 P0，再请我确认 P1，复核必留接口。",
    "在工程外执行 pinbridge agent-gate <工程> --stage S4_PCB --run-dir outputs/run "
    "--native-report outputs/drc.json --requirements outputs/requirements.json --json。"
    "使用当前版本原生 DRC，检查飞线、间距与孔边铜距。保持阈值复跑，列出 SKIPPED，禁止据此放行上电。",
)
_PRIVATE = re.compile(r"(?i)[a-z]:[/\\]|[/\\]{2}|(?:^|[^\w])[/\\][\w.]|sk-[\w-]{5,}|"
                      r"bearer\s+\S+|(?:api[_ -]?key|token|password|secret|authorization)\s*[:=]")
_SECRET_KEY = re.compile(r"(?i)api[_ -]?key|token|password|secret|authorization|credential|^key$")


def _public(value):
    if isinstance(value, dict):
        return {_public(k): _public(v) for k, v in value.items() if not _SECRET_KEY.search(k)}
    if isinstance(value, (tuple, list)):
        return [_public(v) for v in value]
    if isinstance(value, str) and _PRIVATE.search(value):
        return "[已脱敏]"
    return value


def _result(**fields):
    return _public({"ok": True, "disclaimer_zh": _NOTICE, **fields})


def _project(project_path):
    if not isinstance(project_path, str):
        raise ValueError("工程路径无效")
    return service_function(validate_project_path)(project_path).resolve()


def _store(project, bucket):
    # get_data_dir creates its directory, so check PINBRIDGE_HOME before calling it.
    configured = os.getenv("PINBRIDGE_HOME", "").strip()
    home = Path(configured) if configured else Path.home() / ".pinbridge-eda"
    root = project if project.is_dir() else project.parent
    key = hashlib.sha256(normalize_project_key(project).encode()).hexdigest()[:16]
    if home.resolve().is_relative_to(root):
        raise ValueError("应用数据目录必须位于工程外")
    _guard_destination(home / bucket / key)
    base = service_function(get_data_dir)().resolve()
    dest = base / bucket / key
    if dest.resolve() != dest or dest.is_relative_to(root):
        raise ValueError("存储目录无效")
    _guard_destination(dest)
    return dest


def _baseline(project):
    path = _store(project, "requirements_store") / "requirements.json"
    if path.is_symlink():
        raise ValueError("需求文件不能为链接")
    return path


def _analysis(root, board, mcu):
    if any(v is not None and not isinstance(v, str) for v in (board, mcu)):
        raise ValueError("板名或主控位号无效")
    return service_function(analyze_project)(root, board=board, mcu_designator=mcu,
                                             include_layout_preview=True, include_review_summary=True)


def gate_overview(project_path, *, board=None, mcu_designator=None):
    project = _project(project_path)
    with _LOCK:
        path = _baseline(project)
        req = load_requirements(path) if path.exists() else None
    layout = None
    with _open_project_root(project) as root:
        data = _analysis(root, board, mcu_designator)
        data["l4_constraints"] = evaluate_l4_pin_constraints(data.get("mcu"))
        if data.get("has_pcb") and not data.get("pcb_skipped"):
            with _workspace() as tmp:
                layout = service_function(inspect_and_render_pcb_layout)(root, tmp, board=board, analysis=data)
    return _result(project_name=data.get("project_name"), project_fingerprint=compute_project_fingerprint(project),
                   parse_coverage=data.get("parse_coverage"), **analysis_checks(data, layout),
                   status_options=CHECK_STATUSES, saved_requirements=req,
                   requirements_eval=evaluate_requirements(req, data) if req else None,
                   prompt_templates=_PROMPTS)


def gate_requirements(project_path, action, *, requirements=None, board=None, mcu_designator=None):
    project = _project(project_path)
    if action not in ("init", "save", "evaluate", "reset"):
        raise ValueError("需求操作无效")
    with _LOCK:
        path = _baseline(project)
        if action == "reset":
            path.unlink(missing_ok=True)
            return _result(saved=False, requirements=None, evaluation=None)
        with _open_project_root(project) as root:
            data = _analysis(root, board, mcu_designator)
        if action == "init":
            req = extract_requirements_draft(data)
        elif action == "evaluate" and requirements is None:
            req = load_requirements(path)
        else:
            if not isinstance(requirements, dict) or requirements != _public(requirements):
                raise ValueError("请提供脱敏需求对象")
            req = load_requirements(requirements)
        evaluation = evaluate_requirements(req, data)
        if action != "evaluate":
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(path, json.dumps(req, ensure_ascii=False, allow_nan=False).encode())
        return _result(saved=path.exists(), requirements=req, evaluation=evaluation)


def _report(value, *, native=False):
    if isinstance(value, str):
        value = json.loads(value.lstrip("\ufeff"))
    if not isinstance(value, (dict, list) if native else dict):
        raise ValueError("报告格式无效")
    # Keep the web boundary strict when both fingerprint keys are supplied.
    if not native and isinstance(value.get("project_fingerprint"), dict):
        manifest = value["project_fingerprint"]
        if "evidence_fingerprint" in value and value["evidence_fingerprint"] != manifest:
            raise ValueError("报告包含冲突的指纹")
    json.dumps(value, allow_nan=False)
    return value


def _binding(result):
    if result and result["status"] == "MATCH":
        return dict(result, status="VALID", message_zh=result["message_zh"].replace("MATCH", "VALID", 1))
    return result


def gate_verify_evidence(project_path, report_json):
    return _result(**_binding(verify_evidence_binding(_project(project_path), _report(report_json))))


def _pending(row):
    actions = [f"{item['code']} · {item['message_zh']} {item['fix_hint_zh']}"
               for item in row["p0_items"] + row["p1_items"] if not item.get("accepted")]
    for name, status in row["check_statuses"].items():
        if status == "FAIL":
            actions.append(f"修复 {name} 并重新检查")
        elif status in ("UNAVAILABLE", "UNKNOWN") or (status == "SKIPPED" and name in row["requested_checks"]):
            actions.append(f"补齐 {name} 证据并重新检查")
    for item in (row.get("requirements_check") or {}).get("regressed", []):
        actions.append(item["message"])
    if not actions and row["decision"] != "READY_FOR_NEXT_STAGE":
        actions.extend(row["decision_reasons"])
    return actions


def gate_run_stage(project_path, stage, *, native_report_json=None, evidence_report_json=None,
                   use_saved_requirements=False, min_power_mil=None, min_signal_mil=None,
                   clearance_mil=None, board=None, mcu_designator=None):
    if stage not in ("S2_SCH", "S4_PCB", "S5_FINAL") or type(use_saved_requirements) is not bool:
        raise ValueError("门禁参数无效")
    if any(v is not None and not isinstance(v, str) for v in (board, mcu_designator)):
        raise ValueError("板名或主控位号无效")
    project = _project(project_path)
    profile = _parameters(min_power_mil, min_signal_mil, clearance_mil)
    with _LOCK:
        req = load_requirements(_baseline(project)) if use_saved_requirements else None
        directory = _store(project, "gate_runs")
        directory.mkdir(parents=True, exist_ok=True)
        with ExitStack() as cleanup:
            reports = {}
            for name, raw in (("native_report", native_report_json), ("evidence_report", evidence_report_json)):
                if raw is not None:
                    obj = _report(raw, native=name == "native_report")
                    with NamedTemporaryFile(dir=directory, suffix=".json", delete=False) as stream:
                        reports[name] = Path(stream.name)
                        cleanup.callback(reports[name].unlink, missing_ok=True)
                        stream.write(json.dumps(obj, ensure_ascii=False).encode())
            row = run_agent_gate(project, directory, stage, requirements=req, profile=profile,
                                 board=board, mcu=mcu_designator, **reports)
    fields = ("stage", "decision", "decision_reasons", "check_statuses", "all_requested_checks_passed",
              "effective_p0_count", "requirements_check", "round_index")
    return _result(**{k: row.get(k) for k in fields}, effective_p1_count=row["unaccepted_p1_count"],
                   evidence_binding=_binding(row.get("evidence_binding")), skipped_checks=row["skipped_checks"],
                   pending_actions=_pending(row))
