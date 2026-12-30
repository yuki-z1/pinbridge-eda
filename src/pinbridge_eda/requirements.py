"""Versioned, reviewable design requirements and deterministic regression checks."""
import json
import re
from collections import defaultdict
from copy import deepcopy
from pathlib import Path

from .convergence import _clean, _guard_destination, _nc
from .evidence import _open_project_root
from .firmware.storage_and_gate import _atomic_write_text
from .topology.polarity_analyzer import _is_ignored_reserved_component
from .topology_engine import analyze_project

_VERSION = "1.0"
_PARAMETERS = {
    "value": ("REQ_COMPONENT_VALUE_CHANGED", "阻值/参数值"),
    "lcsc_part": ("REQ_COMPONENT_LCSC_CHANGED", "立创料号"),
}
_MANUAL = (
    ("manual_review", "核验原厂手册电平与器件规格"),
    ("manual_review", "复核原生 ERC/DRC、焊盘与图面"),
    ("hardware_bench", "打样后空载上电与核心功能实测"),
)
_FIELDS = {
    "required_components": ("id", "designator", "name", "footprint", "category"),
    "required_interfaces": ("id", "net", "mcu_pin", "role"),
    "manual_verify_items": ("id", "stage", "description", "status"),
}
_OPTIONAL = {
    "user_decisions": ("id", "confirmed_requirement"),
    "change_log": ("id", "previous_decision", "reason", "new_confirmation"),
}
_LINKS = {
    "linked_component_ids": "required_components",
    "linked_interface_ids": "required_interfaces",
    "linked_manual_ids": "manual_verify_items",
}


def _same_lcsc_part(before: str, after: str) -> bool:
    return before.casefold().split() == after.casefold().split()


def _same_component_value(before: str, after: str) -> bool:
    def normalize(value):
        value = " ".join(value.split())
        # Only the standalone kilo / kilohm convention permits a capital K.
        return re.sub(r"^([+-]?\d+(?:\.\d+)?)\s*[kK](Ω)?$", r"\1k\2", value)

    return normalize(before) == normalize(after)


def _signal(value):
    return bool(value and value.upper() not in {"POWER", "UNCONNECTED", "NC", "DNC"} and not _nc(value))


def _object(value):
    if isinstance(value, (str, Path)):
        try:
            value = json.loads(Path(value).read_text("utf-8-sig"))
        except (ValueError, RecursionError):
            raise ValueError("无效的 JSON 文件") from None
    if not isinstance(value, dict):
        raise ValueError("需要 JSON 对象")
    return value


def _fields(row, keys):
    if not isinstance(row, dict):
        raise ValueError("需求条目必须是对象")
    for key in keys:
        value = row.get(key)
        if not isinstance(value, str) or (not value.strip() and key not in ("name", "footprint")):
            raise ValueError(f"需求文字字段无效或缺失：{key}")


def _strings(values):
    if (not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values)
            or len(set(values)) != len(values)):
        raise ValueError("需要不重复的非空文字列表")


def _optional_text(row, *keys):
    for key in keys:
        if key in row and not isinstance(row[key], str):
            raise ValueError(f"需求字段 {key} 必须是字符串")


def load_requirements(requirements_or_path) -> dict:
    data = _object(requirements_or_path)
    if data.get("schema_version") != _VERSION or "mcu" not in data:
        raise ValueError("需求版本错误或缺少主控字段")
    _fields(data, ("project_name",))
    if data["mcu"] is not None:
        _fields(data["mcu"], ("designator", "name"))
    _strings(data.get("required_power_rails"))
    ids = set()
    for key, fields in {**_FIELDS, **_OPTIONAL}.items():
        if key in _OPTIONAL and key not in data:
            continue
        if not isinstance(data.get(key), list):
            raise ValueError(f"缺少需求列表：{key}")
        for row in data[key]:
            _fields(row, fields)
            if key == "required_components":
                for field in _PARAMETERS:
                    if row.get(field) is not None and not isinstance(row[field], str):
                        raise ValueError(f"需求文字字段无效：{field}")
            if row["id"] in ids:
                raise ValueError("需求编号重复")
            ids.add(row["id"])
            if key == "required_interfaces":
                _strings(row.get("peer_designators"))
                if not all(_signal(row[k].strip()) for k in ("net", "role", "mcu_pin")):
                    raise ValueError("接口不得包含电源或未连接脚")
            if key == "manual_verify_items":
                if (row["stage"] not in ("manual_review", "hardware_bench")
                        or row["status"] not in ("pending", "verified")):
                    raise ValueError("人工核验阶段或状态无效")
                if "required_evidence" in row:
                    _fields(row, ("required_evidence",))
                _optional_text(row, "evidence_ref")
                if type(row.get("blocks_gate", False)) is not bool:
                    raise ValueError("人工核验 blocks_gate 必须是布尔值")
            if key == "user_decisions":
                _optional_text(row, "user_quote", "evidence_required", "notes")
                if row.get("confirmation_status", "confirmed") not in ("confirmed", "superseded"):
                    raise ValueError("用户决定 confirmation_status 无效")
                for link, group in _LINKS.items():
                    if link in row:
                        _strings(row[link])
                        if set(row[link]).difference(item["id"] for item in data[group]):
                            raise ValueError(f"{link} 引用了 {group} 中不存在的编号")
            if key == "change_log":
                _fields(row, (k for k in ("target_id", "confirmed_by", "confirmed_at") if k in row))
                if "affected_ids" in row:
                    _strings(row["affected_ids"])
    return data


def _clean_record(value):
    if isinstance(value, dict):
        return {_clean(k): _clean_record(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean_record(v) for v in value]
    return _clean(value) if isinstance(value, str) else value


def record_approved_requirement_change(requirements_or_path, previous_decision, reason, new_confirmation,
                                       *, change_id=None, target_id=None, confirmed_by=None,
                                       confirmed_at=None, affected_ids=None, updater=None, out_path=None):
    """Apply the caller's approved edits to a copy and append to the original audit trail."""
    original = load_requirements(requirements_or_path)
    result = deepcopy(original)
    if updater is not None:
        if not callable(updater):
            raise ValueError("updater 必须可调用")
        updated = updater(result)
        if updated is not None:
            if not isinstance(updated, dict):
                raise ValueError("updater 必须返回字典或 None")
            result.update(deepcopy(updated))
    history = result["change_log"] = deepcopy(original.get("change_log", []))
    load_requirements(result)
    if change_id is None:
        used = {r["id"] for group in (*_FIELDS, *_OPTIONAL) for r in result.get(group, [])}
        n = len(history) + 1
        while f"change-{n}" in used:
            n += 1
        change_id = f"change-{n}"
    entry = dict(id=change_id, previous_decision=previous_decision, reason=reason,
                 new_confirmation=new_confirmation)
    optional = dict(target_id=target_id, confirmed_by=confirmed_by, confirmed_at=confirmed_at,
                    affected_ids=affected_ids)
    entry.update({k: deepcopy(v) for k, v in optional.items() if v is not None})
    history.append(entry)
    load_requirements(result)
    if out_path is not None:
        path = Path(out_path)
        _guard_destination(path)
        safe = load_requirements(_clean_record(result))
        _atomic_write_text(path, (json.dumps(safe, ensure_ascii=False, indent=2) + "\n").encode())
    return result


def _analysis(source, board, mcu):
    if isinstance(source, dict) or (Path(source).suffix.lower() == ".json" and Path(source).is_file()):
        data = _object(source)
        for key in ("analysis", "compact"):
            if isinstance(data.get(key), dict):
                data = {**data[key], **data}
        return data
    with _open_project_root(source) as root:
        return analyze_project(root, board=board, mcu_designator=mcu, include_layout_preview=True)


def _draft(data):
    chip = data.get("mcu") or {}
    if not isinstance(chip, dict) or not isinstance(data.get("components", []), (list, dict)):
        raise ValueError("分析快照中的主控或器件字段无效")
    controller = {k: _clean(chip.get(k)) for k in ("designator", "name")} if chip else None
    components = []
    ignored = set()
    parts = data.get("components") or []
    for part in parts.values() if isinstance(parts, dict) else parts:
        ref = _clean(part.get("designator"))
        if not ref or part.get("reserved") or part.get("dnp") or _is_ignored_reserved_component(part, ""):
            ignored.add(ref)
            continue
        suppliers = (_clean(part.get(k)).strip() for k in ("lcsc_id", "lcsc_part", "lcsc", "supplier_part"))
        components.append(dict(id="component-" + ref, designator=ref, name=_clean(part.get("name")),
                               value=_clean(part.get("value")).strip(),
                               lcsc_part=next(filter(bool, suppliers), ""),
                               footprint=_clean(part.get("footprint")),
                               category=_clean(part.get("category") or part.get("kind") or "OTHER")))
    rails = (data.get("power_summary") or {}).get("power_rails")
    if rails is None:
        rails = [p.get("net") for p in chip.get("pins", []) if p.get("role") == "POWER"]
    names = {_clean(r.get("net") if isinstance(r, dict) else r) for r in rails}
    interfaces = []
    for p in chip.get("pins", []):
        number = _clean(p.get("pin_num"))
        net = _clean(p.get("net")).strip()
        role = _clean(p.get("role") or "SIGNAL")
        if (not all(map(_signal, (number, net, role))) or p.get("no_connect")
                or _nc(_clean(p.get("pin_name")))):
            continue
        peers = {_clean(peer.get("designator") if isinstance(peer, dict) else re.split(r"[.(]", peer)[0])
                 for peer in p.get("peers") or []}
        interfaces.append(dict(id="interface-" + number, net=net, mcu_pin=number, role=role,
                               peer_designators=sorted(peers - ignored - {"", controller["designator"] if controller else ""})))
    return dict(schema_version=_VERSION, project_name=_clean(data.get("project_name")) or "未命名工程",
                mcu=controller, required_components=components, required_power_rails=sorted(names - {""}),
                required_interfaces=interfaces,
                manual_verify_items=[dict(id=f"manual-{i}", stage=stage, description=desc, status="pending")
                                     for i, (stage, desc) in enumerate(_MANUAL, 1)])


def extract_requirements_draft(project_path, *, board=None, mcu=None) -> dict:
    raw_data = _analysis(project_path, board, mcu)
    if raw_data.get("components") is None:
        raise ValueError("快照缺少完整器件列表，请传入完整 analyze JSON 或原始工程路径执行需求核对")
    return load_requirements(_draft(raw_data))


def _interfaces(baseline, current, record):
    pins = {r["mcu_pin"]: r for r in current}
    sources = defaultdict(set)
    for r in baseline:
        if p := pins.get(r["mcu_pin"]):
            sources[p["net"]].add(r["net"])
    for r in baseline:
        pin, net = r["mcu_pin"], r["net"]
        p = pins.get(pin)
        if not p or len(sources[p["net"]]) > 1:
            record(r["id"], f"{pin} 脚 {net} 缺失或合并", "REQ_INTERFACE_MISSING", r["peer_designators"])
            continue
        peers, now = set(r["peer_designators"]), set(p["peer_designators"])
        lost = peers - now
        swapped = any(other["net"] != net and (
            p["net"] == other["net"] or
            (lost and now and now == set(other["peer_designators"]))) for other in baseline)
        swapped |= any(q["mcu_pin"] != pin and (
            (p["net"] != net and q["net"] == net) or
            (lost and peers == set(q["peer_designators"]))) for q in current)
        if swapped:
            record(r["id"], f"{pin} 脚 {net} 映射互换", "REQ_INTERFACE_SWAPPED", peers | now)
        elif lost:
            record(r["id"], f"{pin} 脚 {net} 丢失 {'、'.join(sorted(lost))}", "REQ_INTERFACE_ENDPOINT_LOST", lost)
        else:
            note = f" 改名为 {p['net']}，端点保持" if net != p["net"] else ""
            record(r["id"], f"{pin} 脚 {net}{note}")


def _manual_evidence(items):
    missing = []
    for item in items:
        if not item.get("blocks_gate"):
            continue
        needed = item.get("required_evidence", "")
        if item["status"] == "pending":
            reason = "必需网表外证据尚未核实"
        elif needed and not item.get("evidence_ref", "").strip():
            reason = "已标为核实但缺少证据位置 evidence_ref"
        else:
            continue
        missing.append(dict(id=item["id"], stage=item["stage"], description=item["description"],
                            required_evidence=needed, reason=reason))
    return _clean_record(missing)


def _decision_results(req, regressed, missing):
    manual = {m["id"]: m for m in req["manual_verify_items"]}
    for decision in req.get("user_decisions", []):
        links = {k: decision.get(k, []) for k in _LINKS}
        engineering = set(map(_clean, links["linked_component_ids"] + links["linked_interface_ids"]))
        linked = [manual[k] for k in links["linked_manual_ids"]]
        failures = [r for r in regressed if r["id"] in engineering]
        manual_ids = set(map(_clean, links["linked_manual_ids"]))
        gaps = [r for r in missing if r["id"] in manual_ids]
        refs = [m["evidence_ref"].strip() for m in linked
                if m["status"] == "verified" and m.get("evidence_ref", "").strip()]
        if failures:
            status = "regressed"
        elif gaps:
            status = "pending_evidence"
        elif (any(m["status"] == "pending" for m in linked)
              or decision.get("evidence_required", "").strip() and not refs):
            status = "verified_with_manual_pending" if engineering else "pending_manual"
        elif engineering or linked:
            status = "verified"
        else:
            status = "unlinked"
        confirmation = decision.get("confirmation_status", "confirmed")
        fields = {k: decision.get(k, "") for k in
                  ("id", "confirmed_requirement", "user_quote", "evidence_required", "notes")}
        yield _clean_record(dict(**fields, **links, user_confirmed=confirmation == "confirmed",
                                 confirmation_status=confirmation, engineering_status=status,
                                 regressed_items=failures, missing_evidence_items=gaps, evidence_refs=refs))


_NEXT = {
    "regressed": "恢复原要求并复核，或取得用户批准、记录变更后重跑门禁",
    "pending_evidence": "补齐必需证据，核实后填写 evidence_ref 并重跑门禁",
    "verified_with_manual_pending": "完成关联人工核验并记录依据",
    "pending_manual": "核实用户要求并附上人工核验依据",
    "verified": "保留本轮证据，改版后复核",
    "unlinked": "关联必留器件、接口或人工核验项",
}


def _impact_category(code):
    if code == "REQ_MCU_CHANGED":
        return "mcu"
    if code == "REQ_COMPONENT_MISSING":
        return "component_missing"
    if code.startswith("REQ_COMPONENT_"):
        return "component_param_changed"
    if code == "REQ_POWER_RAIL_MISSING":
        return "power_rail"
    if code in ("REQ_BASELINE_SILENT_REPLACED", "REQ_BASELINE_UNAUTHORIZED_CHANGE"):
        return "baseline"
    return "interface"


def _impact_line(item):
    suffix = {"REQ_COMPONENT_MISSING": "缺失", "REQ_POWER_RAIL_MISSING": "缺失",
              "REQ_MCU_CHANGED": "变更或缺失", "REQ_COMPONENT_SPEC_CHANGED": "名称或封装变化"}
    return item["message"] + suffix.get(item["code"], "")


def _acceptance_items(decisions, verified, regressed, missing):
    covered = set()
    for d in decisions:
        status = d["engineering_status"]
        ids = d["linked_component_ids"] + d["linked_interface_ids"]
        covered.update(ids + d["linked_manual_ids"])
        original = d["confirmed_requirement"]
        if d["user_quote"]:
            original += f"（用户原话“{d['user_quote']}”）"
        results = [r["code"] + " " + _impact_line(r) for r in d["regressed_items"]]
        results.extend(f"{m['description']} {m['reason']} {m['required_evidence']}"
                       for m in d["missing_evidence_items"])
        results.extend(f"{v['message']} 已核实" for v in verified if v["id"] in ids)
        if status in ("pending_manual", "verified_with_manual_pending"):
            results.append("待人工核实 " + d["evidence_required"])
        elif status == "unlinked":
            results.append("尚无关联核验项")
        elif status == "verified" and d["linked_manual_ids"]:
            results.append("关联人工项已核实")
        source = "manual_verify_items" if d["linked_manual_ids"] and not ids else "requirements_check"
        if status == "pending_evidence":
            source = "requirements_evidence"
        elif status in ("pending_manual", "verified_with_manual_pending"):
            source = "manual_verify_items"
        locations = ids + d["linked_manual_ids"] + d["evidence_refs"]
        yield dict(requirement_id=d["id"], original_requirement=original, user_confirmed=d["user_confirmed"],
                   engineering_status=status, actual_result="；".join(results),
                   evidence_location="、".join(locations) or "未关联", source_check=source, next_step=_NEXT[status])
    for r in regressed:
        if r["id"] not in covered:
            yield dict(requirement_id=r["id"], original_requirement="保留基线要求 " + r["id"],
                       user_confirmed=False, engineering_status="regressed",
                       actual_result=r["code"] + " " + _impact_line(r), evidence_location="regressed/" + r["id"],
                       source_check="requirements_check", next_step=_NEXT["regressed"])
    for m in missing:
        if m["id"] not in covered:
            yield dict(requirement_id=m["id"], original_requirement=m["description"],
                       user_confirmed=False, engineering_status="pending_evidence",
                       actual_result=m["reason"] + " " + m["required_evidence"],
                       evidence_location="manual_verify_items/" + m["id"],
                       source_check="requirements_evidence", next_step=_NEXT["pending_evidence"])


def _summarize(result):
    categories = dict(mcu=0, component_missing=0, component_param_changed=0, power_rail=0, interface=0)
    for r in result["regressed"]:
        category = _impact_category(r["code"])
        categories[category] = categories.get(category, 0) + 1
    result["impact_summary"].update(has_impact=bool(result["regressed"]), counts_by_category=categories,
                                    lines_zh=[_impact_line(r) for r in result["regressed"]])
    counts = {k: len(result[k]) for k in ("verified", "regressed", "pending_manual", "pending_hardware")}
    missing = result["missing_required_evidence"]
    pending = counts["pending_manual"] + counts["pending_hardware"]
    status = ("FAIL" if counts["regressed"] else "BLOCKED_MISSING_EVIDENCE" if missing
              else "PASS_WITH_MANUAL_PENDING" if pending else "PASS")
    summary = (f"已验 {counts['verified']}，退化 {counts['regressed']}，待人工 {counts['pending_manual']}，"
               f"待实物 {counts['pending_hardware']}")
    if missing:
        summary += f"，缺必需证据 {len(missing)}"
    result.update(status=status, has_regression=bool(counts["regressed"]), counts=counts,
                  has_missing_evidence=bool(missing), summary_zh=summary,
                  acceptance_items=list(_acceptance_items(result["user_decision_results"], result["verified"],
                                                          result["regressed"], missing)))
    return result


def evaluate_requirements(requirements_or_path, analysis_or_project, *, board=None, mcu=None) -> dict:
    req = load_requirements(requirements_or_path)
    raw_data = _analysis(analysis_or_project, board, mcu)
    if req["required_components"] and raw_data.get("components") is None:
        raise ValueError("快照缺少完整器件列表，请传入完整 analyze JSON 或原始工程路径执行需求核对")
    current = _draft(raw_data)
    verified, regressed = [], []

    affected = set()

    def record(key, message, code=None, refs=()):
        item = dict(id=_clean(key), message=_clean(message))
        if code:
            regressed.append(dict(item, code=code))
            if _impact_category(code) == "interface" and req["mcu"]:
                affected.add(_clean(req["mcu"]["designator"]))
            affected.update(_clean(ref) for ref in refs)
        else:
            verified.append(item)

    if req["mcu"]:
        changed = any(req["mcu"][k] != (current["mcu"] or {}).get(k) for k in ("designator", "name"))
        record("mcu", "主控 " + req["mcu"]["designator"], "REQ_MCU_CHANGED" if changed else None,
               [chip["designator"] for chip in (req["mcu"], current["mcu"]) if chip])
    parts = {p["designator"]: p for p in current["required_components"]}
    for r in req["required_components"]:
        part = parts.get(r["designator"])
        ref = _clean(r["designator"])
        label = "器件 " + ref
        if not part:
            record(r["id"], label, "REQ_COMPONENT_MISSING", [ref])
            continue
        changes = []
        if any(part[k] != r[k] for k in ("name", "footprint")):
            changes.append(("REQ_COMPONENT_SPEC_CHANGED", label))
        for field, (code, description) in _PARAMETERS.items():
            before, after = _clean(r.get(field)).strip(), part[field]
            same = _same_component_value if field == "value" else _same_lcsc_part
            if before and not same(before, after):
                changes.append((code, f"{label} {description}变化：{before} → {after or '未提供'}"))
        for code, message in changes:
            record(r["id"], message, code, [ref])
        if not changes:
            record(r["id"], label)
    for net in req["required_power_rails"]:
        record("rail-" + net, "供电轨 " + net,
               "REQ_POWER_RAIL_MISSING" if net not in current["required_power_rails"] else None)
    _interfaces(req["required_interfaces"], current["required_interfaces"], record)
    groups = dict(verified=verified, regressed=regressed, pending_manual=[], pending_hardware=[])
    for item in req["manual_verify_items"]:
        if item["status"] == "pending":
            key = "pending_manual" if item["stage"] == "manual_review" else "pending_hardware"
            groups[key].append({k: _clean(item[k]) for k in _FIELDS["manual_verify_items"]})
    missing = _manual_evidence(req["manual_verify_items"])
    return _summarize(dict(
        schema_version=_VERSION, **groups, missing_required_evidence=missing,
        blocking_manual_count=sum(m.get("blocks_gate", False) for m in req["manual_verify_items"]),
        user_decision_results=list(_decision_results(req, regressed, missing)),
        approved_changes=_clean_record(req.get("change_log", [])),
        impact_summary=dict(affected_designators=sorted(affected - {""})),
        disclaimer_zh="需求核对不能替代人工复核与实板验证。"))


def write_requirements_draft(project_path, out_path, *, board=None, mcu=None) -> dict:
    target = Path(out_path)
    _guard_destination(target)
    if target.resolve() == Path(project_path).resolve():
        raise PermissionError("禁止覆盖输入工程")
    with _open_project_root(project_path) as root:
        if target.resolve().is_relative_to(root.resolve()):
            raise PermissionError("请将清单写到工程外")
        draft = extract_requirements_draft(root, board=board, mcu=mcu)
    _atomic_write_text(target, (json.dumps(draft, ensure_ascii=False, indent=2) + "\n").encode())
    return draft
