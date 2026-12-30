"""Versioned, reviewable design requirements and deterministic regression checks."""
import json
import re
from collections import defaultdict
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


def load_requirements(requirements_or_path) -> dict:
    data = _object(requirements_or_path)
    if data.get("schema_version") != _VERSION or "mcu" not in data:
        raise ValueError("需求版本错误或缺少主控字段")
    _fields(data, ("project_name",))
    if data["mcu"] is not None:
        _fields(data["mcu"], ("designator", "name"))
    _strings(data.get("required_power_rails"))
    ids = set()
    for key, fields in _FIELDS.items():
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
    return data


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


def evaluate_requirements(requirements_or_path, analysis_or_project, *, board=None, mcu=None) -> dict:
    req = load_requirements(requirements_or_path)
    raw_data = _analysis(analysis_or_project, board, mcu)
    if req["required_components"] and raw_data.get("components") is None:
        raise ValueError("快照缺少完整器件列表，请传入完整 analyze JSON 或原始工程路径执行需求核对")
    current = _draft(raw_data)
    verified, regressed = [], []

    categories = dict(mcu=0, component_missing=0, component_param_changed=0, power_rail=0, interface=0)
    affected = set()
    lines = []

    def record(key, message, code=None, refs=()):
        item = dict(id=_clean(key), message=_clean(message))
        if code:
            regressed.append(dict(item, code=code))
            if code == "REQ_MCU_CHANGED":
                category, suffix = "mcu", "变更或缺失"
            elif code == "REQ_COMPONENT_MISSING":
                category, suffix = "component_missing", "缺失"
            elif code.startswith("REQ_COMPONENT_"):
                category = "component_param_changed"
                suffix = "名称或封装变化" if code == "REQ_COMPONENT_SPEC_CHANGED" else ""
            elif code == "REQ_POWER_RAIL_MISSING":
                category, suffix = "power_rail", "缺失"
            else:
                category, suffix = "interface", ""
                if req["mcu"]:
                    affected.add(_clean(req["mcu"]["designator"]))
            categories[category] += 1
            affected.update(_clean(ref) for ref in refs)
            lines.append(item["message"] + suffix)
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
            if before and before.casefold().split() != after.casefold().split():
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
    counts = {k: len(v) for k, v in groups.items()}
    pending = counts["pending_manual"] + counts["pending_hardware"]
    status = "FAIL" if regressed else "PASS_WITH_MANUAL_PENDING" if pending else "PASS"
    summary = (f"已验 {len(verified)}，退化 {len(regressed)}，待人工 {counts['pending_manual']}，"
               f"待实物 {counts['pending_hardware']}")
    return dict(schema_version=_VERSION, status=status, has_regression=bool(regressed), **groups,
                impact_summary=dict(has_impact=bool(regressed), counts_by_category=categories,
                                    affected_designators=sorted(affected - {""}), lines_zh=lines),
                counts=counts, summary_zh=summary, disclaimer_zh="需求核对不能替代人工复核与实板验证。")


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
