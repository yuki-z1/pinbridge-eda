"""嘉立创EDA专业版 .eprj3 文件夹工程与 V3/V4 最终一致性日志文档解析器。

格式依据嘉立创EDA专业版官方文档及 .eprj3 公开容器格式规范：
- 一个 .esch2 / .epcb2 / .epan2 容器由多个 DOCHEAD 子文档拼接组成，最后一个为主文档（SCH_PAGE / PCB / PANEL）
- 前置内嵌 SYMBOL 子文档保留每个器件的引脚定义（编号、名称、电气类型、局部坐标、partId）
- 每行格式：{"type","id","ticket"}||{...}|，切分只按第一个 '||' 进行
- 空体行（如 {"type":"ATTR",...}|||）为合法占位记录；内层为 ""（即 ||""|）表示删除该 (type, id) 记录；DELETE_DOC 表示整文档删除
"""

from __future__ import annotations

import json
import math
import re
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pinbridge_eda.epro2_loader import (
    Epro2FormatError,
    _footprint_uuid,
    _load_json,
    is_epro2_path,
    is_legacy_eprj2_path,
    is_legacy_epro_path,
    raise_if_legacy_project_path,
)

_TEMPLATE_RE = re.compile(r"^=\{(.+?)\}$")
_HEX16_RE = re.compile(r"^(?:[0-9a-f]{16}|[0-9a-f]{32})$", re.IGNORECASE)
_UUID_RE = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,})$",
    re.IGNORECASE,
)
_PART_UNIT_SUFFIX_RE = re.compile(r"(?:[._]\d{1,2})$")
_MEANINGLESS_PART_ID_RE = re.compile(
    r"^(?:part|unit|subpart|sym|symbol|comp|component|dev|device|main|other|default|none|null|unknown|missing|e\d+|ie\d+|p\d+|u\d*)$",
    re.IGNORECASE,
)
_GENERIC_RF_BAND_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?\s*G(?:HZ)?(?:\s*/\s*\d+(?:\.\d+)?\s*G(?:HZ)?)*)$",
    re.IGNORECASE,
)
_SKIP_SCAN_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        "node_modules",
        "outputs",
        ".venv",
        "venv",
        "build",
        "dist",
    }
)


_PURE_VER_RE = re.compile(r"^(v|ver|rev|r)[_-]?(\d+(?:\.\d+)*)$", re.IGNORECASE)
_SUFFIX_VER_RE = re.compile(r"^(.+?)[_-](v|ver|rev|r)[_-]?(\d+(?:\.\d+)*)$", re.IGNORECASE)
_WORD_VER_MAP = {
    "old": ("_old_new", 0),
    "new": ("_old_new", 1),
    "before": ("_before_after", 0),
    "after": ("_before_after", 1),
}
_WORD_SUFFIX_RE = re.compile(r"^(.+?)[_-](old|new|before|after)$", re.IGNORECASE)


def _parse_version_key(dir_name: str) -> tuple[str, str, tuple[int, ...]] | None:
    """从目录末级名称解析 (分组基名, 版本前缀家族, 可比较版本元组)。"""
    name = dir_name.strip()
    lower = name.lower()
    if lower in _WORD_VER_MAP:
        fam, rank = _WORD_VER_MAP[lower]
        return ("", fam, (rank,))
    m_wsuf = _WORD_SUFFIX_RE.match(name)
    if m_wsuf:
        fam, rank = _WORD_VER_MAP[m_wsuf.group(2).lower()]
        return (m_wsuf.group(1).lower(), fam, (rank,))
    m_pure = _PURE_VER_RE.match(name)
    if m_pure:
        ver_tuple = tuple(int(part) for part in m_pure.group(2).split("."))
        return ("", m_pure.group(1).lower(), ver_tuple)
    m_suf = _SUFFIX_VER_RE.match(name)
    if m_suf:
        ver_tuple = tuple(int(part) for part in m_suf.group(3).split("."))
        return (m_suf.group(1).lower(), m_suf.group(2).lower(), ver_tuple)
    return None


def suggest_diff_pairs(discovered_projects: list[dict[str, str]]) -> list[dict[str, str]]:
    """在同一父目录下识别疑似前后版本工程对，提示直接调用 diff 做改版对比。"""
    if len(discovered_projects) < 2:
        return []

    by_parent: dict[str, list[dict[str, str]]] = {}
    for item in discovered_projects:
        parent_key = str(Path(item["rel_path"]).parent)
        by_parent.setdefault(parent_key, []).append(item)

    pairs: list[dict[str, str]] = []
    seen_pair_dirs: set[tuple[str, str]] = set()

    def _append_pair(v1: dict[str, str], v2: dict[str, str], reason: str) -> None:
        key = (v1["project_dir"], v2["project_dir"])
        if key in seen_pair_dirs:
            return
        seen_pair_dirs.add(key)
        pairs.append(
            {
                "v1_rel_path": v1["rel_path"],
                "v2_rel_path": v2["rel_path"],
                "v1_dir": v1["project_dir"],
                "v2_dir": v2["project_dir"],
                "reason": reason,
                "suggested_command": f'python -m pinbridge_eda diff "{v1["project_dir"]}" "{v2["project_dir"]}" --json',
            }
        )

    for _parent, group in sorted(by_parent.items(), key=lambda kv: kv[0].lower()):
        if len(group) < 2:
            continue

        matched_dirs: set[str] = set()
        # 规则 1：识别纯版本目录（v1/v2 等）或相同基名版本后缀目录（board_v1/board_v2 等）
        ver_buckets: dict[tuple[str, str], list[tuple[tuple[int, ...], dict[str, str]]]] = {}
        for item in group:
            leaf = Path(item["rel_path"]).name
            parsed_ver = _parse_version_key(leaf)
            if parsed_ver is not None:
                base, fam, ver_tuple = parsed_ver
                ver_buckets.setdefault((base, fam), []).append((ver_tuple, item))

        for (_base, _fam), items in sorted(ver_buckets.items(), key=lambda kv: kv[0]):
            if len(items) < 2:
                continue
            items.sort(key=lambda pair: (pair[0], pair[1]["rel_path"].lower()))
            for idx in range(len(items) - 1):
                v1 = items[idx][1]
                v2 = items[idx + 1][1]
                if items[idx][0] == items[idx + 1][0]:
                    continue
                _append_pair(v1, v2, "目录版本命名对")
                matched_dirs.add(v1["project_dir"])
                matched_dirs.add(v2["project_dir"])

        # 规则 2：同父目录下尚未配对但共享相同 .eprj3 文件名或工程 name 的前后版本对
        remaining = [item for item in group if item["project_dir"] not in matched_dirs]
        if len(remaining) >= 2:
            by_idx_name: dict[str, list[dict[str, str]]] = {}
            by_proj_name: dict[str, list[dict[str, str]]] = {}
            for item in remaining:
                idx_file = item.get("index_file") or ""
                if idx_file:
                    by_idx_name.setdefault(Path(idx_file).name.lower(), []).append(item)
                pname = str(item.get("name") or "").strip().lower()
                if pname:
                    by_proj_name.setdefault(pname, []).append(item)

            for idx_name, sub in sorted(by_idx_name.items(), key=lambda kv: kv[0]):
                if len(sub) < 2:
                    continue
                sub_sorted = sorted(sub, key=lambda x: x["rel_path"].lower())
                for idx in range(len(sub_sorted) - 1):
                    v1, v2 = sub_sorted[idx], sub_sorted[idx + 1]
                    _append_pair(v1, v2, f"同名 .eprj3 工程对 ({idx_name})")
                    matched_dirs.add(v1["project_dir"])
                    matched_dirs.add(v2["project_dir"])

            for pname, sub in sorted(by_proj_name.items(), key=lambda kv: kv[0]):
                sub_left = [it for it in sub if it["project_dir"] not in matched_dirs]
                if len(sub_left) < 2:
                    continue
                sub_sorted = sorted(sub_left, key=lambda x: x["rel_path"].lower())
                for idx in range(len(sub_sorted) - 1):
                    v1, v2 = sub_sorted[idx], sub_sorted[idx + 1]
                    _append_pair(v1, v2, f"同名工程对 ({pname})")

    return pairs


class MultiProjectParentError(ValueError):
    """传入目录本身非单个工程，但其子目录下包含一个或多个 .eprj3 工程时抛出。"""

    def __init__(
        self,
        parent_dir: str | Path,
        discovered_projects: list[dict[str, str]],
        hint: str | None = None,
        suggested_diff_pairs: list[dict[str, str]] | None = None,
    ) -> None:
        self.parent_dir = str(parent_dir)
        self.discovered_projects = list(discovered_projects)
        self.suggested_diff_pairs = (
            list(suggested_diff_pairs) if suggested_diff_pairs is not None else suggest_diff_pairs(self.discovered_projects)
        )
        self.hint = hint or "请改用上方列出的具体子工程目录（或直接传入对应的 .eprj3 文件路径）重新执行命令。"
        lines = [
            f"检测到传入目录为多工程父目录（当前目录本身不是单个 .eprj3 工程）: {self.parent_dir}",
            f"在子目录下共扫描到 {len(self.discovered_projects)} 个 .eprj3 工程，请指定其中一个：",
        ]
        for idx, item in enumerate(self.discovered_projects, start=1):
            label = f"{item['rel_path']} ({item['name']})" if item.get("name") else item["rel_path"]
            lines.append(f"  {idx}. {label} -> {item['project_dir']}")
        if self.suggested_diff_pairs:
            lines.append("检测到疑似改版对照工程对（可直接执行 diff）：")
            for pair in self.suggested_diff_pairs:
                lines.append(f"  - {pair['v1_rel_path']} <-> {pair['v2_rel_path']} ({pair['reason']})")
        lines.append(f"提示: {self.hint}")
        super().__init__("\n".join(lines))


@dataclass
class ParseWarning:
    """解析过程中发现的格式告警或损坏行诊断信息。"""

    file: str
    line: int
    message: str
    code: str = "PARSE_WARNING"


@dataclass
class ComponentSummary:
    """从原理图解析出的真实器件及几何与属性摘要。"""

    id: str
    designator: str = ""
    name: str = ""
    footprint: str = ""
    lcsc_id: str = ""
    part_class: str = ""
    datasheet: str = ""
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    is_mirror: bool = False
    symbol_uuid: str = ""
    part_id: str = ""
    y_axis_direction: str = "down"
    attributes: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    value: str = ""


@dataclass
class ParsedLogDocument:
    """单个 V3/V4 日志容器文档（.esch2 / .epcb2 / .epan2）主文档解析结果。"""

    path: str
    doc_type: str = ""
    title: str = ""
    deleted: bool = False
    embedded_doc_count: int = 0
    raw_component_count: int = 0
    y_axis_direction: str = "down"
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    components: list[ComponentSummary] = field(default_factory=list)
    net_labels: list[str] = field(default_factory=list)
    ports: list[str] = field(default_factory=list)
    wire_count: int = 0
    embedded_symbols: dict[str, Any] = field(default_factory=dict)
    embedded_devices: dict[str, Any] = field(default_factory=dict)
    embedded_footprints: dict[str, Any] = field(default_factory=dict)
    wire_segments: list[dict[str, Any]] = field(default_factory=list)
    floating_net_labels: list[dict[str, Any]] = field(default_factory=list)
    net_flag_nodes: list[dict[str, Any]] = field(default_factory=list)
    no_connect_nodes: list[dict[str, Any]] = field(default_factory=list)
    bus_segments: list[dict[str, Any]] = field(default_factory=list)
    bus_entries: list[dict[str, Any]] = field(default_factory=list)
    short_bridges: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[ParseWarning] = field(default_factory=list)
    parse_stats: dict[str, Any] = field(default_factory=dict)
    drawing_frames: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """转换为可 JSON 序列化的字典。"""
        return asdict(self)


def _normalize_id(raw_id: Any, rec_type: str) -> str:
    """将字符串或数组形式的图元 ID 规范化为可哈希键。"""
    if raw_id is None or raw_id == "":
        return rec_type
    if isinstance(raw_id, str):
        return raw_id
    return json.dumps(raw_id, ensure_ascii=False, sort_keys=True)


def _strip_inner_line(raw_inner: str) -> str:
    """去除日志行内层文本末尾的换行与可选结尾竖线分隔符。"""
    text = raw_inner.strip()
    if text.endswith("|"):
        text = text[:-1].rstrip()
    return text


def _extract_name_from_part_id(part_id: str, designator: str = "") -> str:
    """当器件常规名称字段均为空时，安全剥离单个多单元后缀并从 partId 回退型号。"""
    raw = str(part_id or "").strip()
    if not raw or _TEMPLATE_RE.match(raw) or _HEX16_RE.match(raw) or _UUID_RE.match(raw):
        return ""
    candidate = _PART_UNIT_SUFFIX_RE.sub("", raw, count=1).strip()
    if len(candidate) < 3 or not re.search(r"[A-Za-z]", candidate):
        return ""
    if _TEMPLATE_RE.match(candidate) or _HEX16_RE.match(candidate) or _UUID_RE.match(candidate):
        return ""
    if _MEANINGLESS_PART_ID_RE.match(candidate):
        return ""
    if designator and candidate.upper() == str(designator).strip().upper():
        return ""
    return candidate


def _resolve_template(value: Any, attrs: dict[str, Any]) -> str:
    """求值 ={Key} 形式的属性引用模板。"""
    if value is None:
        return ""
    text = str(value).strip()
    match = _TEMPLATE_RE.match(text)
    if not match:
        return text
    ref_key = match.group(1).strip()
    resolved = attrs.get(ref_key)
    if resolved is not None and str(resolved).strip():
        return str(resolved).strip()
    return text


def _parse_device_name_json(raw_device_name: Any) -> str:
    """从 COMPONENT.attrs.DeviceName 或 FootprintName JSON 字符串中提取可读名称。"""
    if not raw_device_name:
        return ""
    if isinstance(raw_device_name, dict):
        name = raw_device_name.get("name")
        return str(name).strip() if isinstance(name, (str, int, float)) and not isinstance(name, bool) else ""
    if isinstance(raw_device_name, str):
        stripped = raw_device_name.strip()
        if not stripped.startswith("{"):
            return raw_device_name
        try:
            obj = _load_json(stripped)
            if isinstance(obj, dict):
                return _parse_device_name_json(obj)
        except json.JSONDecodeError:
            return ""
        return raw_device_name
    return ""


def _is_drawing_frame(
    attrs: dict[str, Any],
    device_name: str,
    designator: str,
    sym_info: dict[str, Any] | None = None,
) -> bool:
    """判断 COMPONENT 是否为图纸边框而非真实电路器件。"""
    meta_doc_type = sym_info.get("meta_doc_type") if isinstance(sym_info, dict) else None
    if meta_doc_type == 20:
        return True
    if designator:
        return False
    if device_name.startswith("Drawing-Symbol"):
        return True
    return "Page Size" in attrs and "@Schematic Name" in attrs


def _is_annotation_only_component(
    sym_info: dict[str, Any] | None,
    attrs: dict[str, Any],
    device_name: str,
    designator: str,
) -> bool:
    """判断 COMPONENT 是否为差分对标志等纯标注类特殊图元（不含 SHORT 等电气短接件）。"""
    meta_doc_type = sym_info.get("meta_doc_type") if isinstance(sym_info, dict) else None
    if meta_doc_type == 31:
        return True
    if designator or attrs.get("Global Net Name"):
        return False
    upper_names = {
        str(device_name or "").strip().upper(),
        str(attrs.get("Name") or "").strip().upper(),
    }
    if upper_names & {"DIFF_PAIR", "DIFFERENTIAL-PAIRS-FLAG"}:
        return True
    return False


def _is_short_bridge_component(
    sym_info: dict[str, Any] | None,
    attrs: dict[str, Any],
    device_name: str,
    designator: str,
) -> bool:
    """判断 COMPONENT 是否为 Short-Symbol（meta_doc_type == 22）电气短接桥图元。"""
    meta_doc_type = sym_info.get("meta_doc_type") if isinstance(sym_info, dict) else None
    if meta_doc_type == 22:
        return True
    if designator or attrs.get("Global Net Name"):
        return False
    upper_names = {
        str(device_name or "").strip().upper(),
        str(attrs.get("Name") or "").strip().upper(),
    }
    return bool(upper_names & {"SHORT-SYMBOL", "SHORT_SYMBOL"})


_INSTANCE_IE_PIN_RE = re.compile(r"^ie(\d+)$", re.IGNORECASE)


def _parse_instance_pin_parent(parent_id: str) -> tuple[str, str]:
    """解析 eNNNN-eNN 或 eNNNN-ieNNNN 实例路径形式的 parentId。"""
    text = str(parent_id or "").strip()
    if "-" not in text:
        return "", ""
    comp_id, raw_pin = text.split("-", 1)
    comp_id = comp_id.strip()
    raw_pin = raw_pin.strip()
    if not comp_id or not raw_pin:
        return "", ""
    m_ie = _INSTANCE_IE_PIN_RE.match(raw_pin)
    pin_id = f"e{m_ie.group(1)}" if m_ie else raw_pin
    return comp_id, pin_id


def _extract_bus_entry_endpoints(
    data: dict[str, Any],
    y_axis_direction: str = "down",
) -> tuple[float, float, float, float] | None:
    """兼容多种 BUSENTRY 字段形态，提取起点与终点世界坐标。"""
    if all(k in data and data.get(k) is not None for k in ("startX", "startY", "endX", "endY")):
        return (
            _to_float(data.get("startX")),
            _to_float(data.get("startY")),
            _to_float(data.get("endX")),
            _to_float(data.get("endY")),
        )
    if all(k in data and data.get(k) is not None for k in ("dotX1", "dotY1", "dotX2", "dotY2")):
        return (
            _to_float(data.get("dotX1")),
            _to_float(data.get("dotY1")),
            _to_float(data.get("dotX2")),
            _to_float(data.get("dotY2")),
        )
    if all(k in data and data.get(k) is not None for k in ("x1", "y1", "x2", "y2")):
        return (
            _to_float(data.get("x1")),
            _to_float(data.get("y1")),
            _to_float(data.get("x2")),
            _to_float(data.get("y2")),
        )
    points = data.get("points")
    if isinstance(points, list) and len(points) >= 2:
        p0, p1 = points[0], points[-1]
        if isinstance(p0, dict) and isinstance(p1, dict) and p0.get("x") is not None and p0.get("y") is not None and p1.get("x") is not None and p1.get("y") is not None:
            return (
                _to_float(p0.get("x")),
                _to_float(p0.get("y")),
                _to_float(p1.get("x")),
                _to_float(p1.get("y")),
            )
    if data.get("x") is not None and data.get("y") is not None:
        sx = _to_float(data.get("x"))
        sy = _to_float(data.get("y"))
        rot = _to_float(data.get("rotation")) % 360.0
        default_len = _to_float(data.get("length"), 10.0)
        dx = _to_float(data.get("dx"), default_len)
        dy = _to_float(data.get("dy"), default_len)
        is_up = str(y_axis_direction or "down").lower() == "up"
        rad = math.radians(rot if is_up else -rot)
        c, s = math.cos(rad), math.sin(rad)
        rx = dx * c - dy * s
        ry = dx * s + dy * c
        return sx, sy, round(sx + rx, 3), round(sy + ry, 3)
    return None


def _unique_preserve_order(items: list[str]) -> list[str]:
    """去除空字符串并保序去重。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        val = item.strip()
        if val and val not in seen:
            seen.add(val)
            result.append(val)
    return result


def _to_float(val: Any, default: float = 0.0) -> float:
    """安全将坐标/角度转换为有限浮点数（过滤 NaN/Inf/-Inf）。"""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        try:
            out = float(val)
        except OverflowError:
            return default
        return out if math.isfinite(out) else default
    try:
        out = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return out if math.isfinite(out) else default


def _merge_subdoc_records(
    rows: list[tuple[dict[str, Any], Any]],
) -> tuple[bool, dict[tuple[str, str], tuple[int, dict[str, Any], Any]]]:
    """在单个子文档内执行 ticket 最终一致性合并与删除标记检查。"""
    deleted = False
    latest_state: dict[tuple[str, str], tuple[int, dict[str, Any], Any]] = {}
    for outer, inner in rows:
        rec_type = str(outer["type"])
        if rec_type == "DELETE_DOC":
            deleted = True
            continue
        ticket_val = outer.get("ticket", 0)
        ticket = ticket_val if isinstance(ticket_val, int) else 0
        norm_id = _normalize_id(outer.get("id"), rec_type)
        state_key = (rec_type, norm_id)
        prev = latest_state.get(state_key)
        if prev is None or ticket >= prev[0]:
            latest_state[state_key] = (ticket, outer, inner)
    return deleted, latest_state


def _extract_attr_map(records_by_type: dict[str, list[tuple[str, dict[str, Any]]]]) -> dict[str, dict[str, Any]]:
    """按 parentId 聚合子文档内的 ATTR 键值对。"""
    attr_map: dict[str, dict[str, Any]] = {}
    for _, payload in records_by_type.get("ATTR", []):
        parent_id = payload.get("parentId") or payload.get("componentId") or payload.get("belongTo")
        key = payload.get("key") or payload.get("name")
        if parent_id and key:
            attr_map.setdefault(str(parent_id), {})[str(key)] = payload.get("value", payload.get("val", ""))
    return attr_map


def _parse_embedded_symbol(rows: list[tuple[dict[str, Any], Any]]) -> tuple[str, dict[str, Any]] | None:
    """从内嵌 SYMBOL 子文档提取 UUID、文档子类型与全部引脚几何信息。"""
    deleted, latest_state = _merge_subdoc_records(rows)
    if deleted:
        return None

    records_by_type: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for (rec_type, norm_id), (_, _, inner) in latest_state.items():
        if inner == "" or not isinstance(inner, dict):
            continue
        records_by_type.setdefault(rec_type, []).append((norm_id, inner))

    head_data = records_by_type.get("DOCHEAD", [("", {})])[0][1]
    if head_data.get("docType") != "SYMBOL" or not head_data.get("uuid"):
        return None

    sym_uuid = str(head_data["uuid"])
    meta_list = records_by_type.get("META", [])
    meta_doc_type = meta_list[0][1].get("docType") if meta_list else None
    canvas_list = records_by_type.get("CANVAS", [])
    canvas_data = canvas_list[0][1] if canvas_list else {}
    sym_y_dir = "up" if canvas_data.get("yAxisDirection") == "up" else "down"
    origin_x = _to_float(canvas_data.get("originX"))
    origin_y = _to_float(canvas_data.get("originY"))
    attr_map = _extract_attr_map(records_by_type)

    pins: list[dict[str, Any]] = []
    part_ids: set[str] = set()
    for idx, (pin_id, pin_data) in enumerate(records_by_type.get("PIN", []), start=1):
        p_attrs = attr_map.get(pin_id, {})
        raw_num = p_attrs.get("Pin Number")
        pin_num = str(raw_num).strip() if raw_num is not None else ""
        if not pin_num:
            pin_num = str(p_attrs.get("Pin Name") or idx).strip()
        pin_name = str(p_attrs.get("Pin Name") or pin_num).strip()
        pin_type = str(p_attrs.get("Pin Type") or "Undefined").strip()
        part_id = str(pin_data.get("partId") or "")
        if part_id:
            part_ids.add(part_id)
        pin_raw_ydir = pin_data.get("yAxisDirection")
        pin_y_dir = pin_raw_ydir if pin_raw_ydir in ("up", "down") else sym_y_dir

        # 兼容 x/y 与 dotX/dotY 两种坐标键名；Power(18)/Port(19) 符号以原点为连接点；
        # 若符号自身带非零 CANVAS 原点偏移，需扣除 (originX, originY) 后再套用实例变换。
        if meta_doc_type in (18, 19):
            px, py = 0.0, 0.0
        else:
            raw_x = pin_data.get("x") if "x" in pin_data else pin_data.get("dotX")
            raw_y = pin_data.get("y") if "y" in pin_data else pin_data.get("dotY")
            px = _to_float(raw_x) - origin_x
            py = _to_float(raw_y) - origin_y

        pins.append(
            {
                "id": pin_id,
                "num": pin_num,
                "name": pin_name,
                "pin_type": pin_type,
                "x": px,
                "y": py,
                "part_id": part_id,
                "y_axis_direction": pin_y_dir,
            }
        )

    sym_info = {
        "uuid": sym_uuid,
        "meta_doc_type": meta_doc_type,
        "title": str(meta_list[0][1].get("title") or "") if meta_list else "",
        "multipart": len(part_ids) > 1,
        "y_axis_direction": sym_y_dir,
        "pins": pins,
    }
    for _, part in records_by_type.get("PART", []):
        bbox = part.get("BBOX")
        if isinstance(bbox, list) and len(bbox) == 4 and all(
            type(v) in (int, float) and math.isfinite(_to_float(v, math.nan)) for v in bbox
        ):
            sym_info["part_bbox"] = bbox
            break
    return sym_uuid, sym_info


def _parse_embedded_device(rows: list[tuple[dict[str, Any], Any]]) -> tuple[str, dict[str, Any]] | None:
    """从内嵌 DEVICE 子文档提取 UUID、标题与标准器件属性（封装、立创 C 码、物料分类等）。"""
    deleted, latest_state = _merge_subdoc_records(rows)
    if deleted:
        return None

    head_data: dict[str, Any] = {}
    meta_data: dict[str, Any] = {}
    for (rec_type, _), (_, _, inner) in latest_state.items():
        if not isinstance(inner, dict):
            continue
        if rec_type == "DOCHEAD":
            head_data = inner
        elif rec_type == "META":
            meta_data = inner

    if head_data.get("docType") != "DEVICE" or not head_data.get("uuid"):
        return None

    dev_uuid = str(head_data["uuid"])
    raw_attrs = meta_data.get("attributes")
    attrs = dict(raw_attrs) if isinstance(raw_attrs, dict) else {}
    return dev_uuid, {
        "uuid": dev_uuid,
        "title": str(meta_data.get("title") or "").strip(),
        "attributes": attrs,
    }


def _parse_embedded_footprint(rows: list[tuple[dict[str, Any], Any]]) -> tuple[str, dict[str, Any]] | None:
    """从内嵌 FOOTPRINT 子文档提取 UUID、封装名与焊盘总数。"""
    deleted, latest_state = _merge_subdoc_records(rows)
    if deleted:
        return None

    head_data: dict[str, Any] = {}
    meta_data: dict[str, Any] = {}
    pad_count = 0
    for (rec_type, _), (_, _, inner) in latest_state.items():
        if not isinstance(inner, dict):
            continue
        if rec_type == "DOCHEAD":
            head_data = inner
        elif rec_type == "META":
            meta_data = inner
        elif rec_type == "PAD":
            pad_count += 1

    if head_data.get("docType") != "FOOTPRINT" or not head_data.get("uuid"):
        return None

    fp_uuid = str(head_data["uuid"])
    return fp_uuid, {
        "uuid": fp_uuid,
        "title": str(meta_data.get("title") or "").strip(),
        "pad_count": pad_count,
    }


def parse_log_document(path: str | Path) -> ParsedLogDocument:
    """解析单个 V3/V4 日志容器文档并应用按 DOCHEAD 分段、ticket 合并与删除规则。"""
    return _parse_log_pages(Path(path))[-1]


_KNOWN_LOG_RECORD_TYPES = frozenset("""
DOCHEAD META CANVAS DELETE_DOC LAYER UNIVERSAL COMPONENT ATTR PIN PART WIRE LINE BUS BUSENTRY
NETLABEL PORT NO_CONNECT NOCONNECT RECT POLY POLYGON CIRCLE ELLIPSE ARC PATH TEXT STRING PAD
PAD_NET VIA FILL POUR POURED REGION
""".split())


# D3_ATTRIBUTE 仅控制 3D 渲染外观（板色、丝印工艺、喷锡色、背景色、基材材质），与电气和机械安全无关。
_KNOWN_IGNORED_METADATA_TYPES = frozenset("""
ACTIVE_LAYER BLOB D3_ATTRIBUTE DIMENSION ELE_PLACEHOLDER GROUP IMAGE LAYER_FILL LAYER_PHYS META_PLACEHOLDER
NET OBJ PANELIZE PREFERENCE PRIMITIVE RULE RULE_SELECTOR RULE_TEMPLATE SILK_OPTS TABLE TEARDROP
""".split())
_ALL_KNOWN_RECORD_TYPES = _KNOWN_LOG_RECORD_TYPES | _KNOWN_IGNORED_METADATA_TYPES


def compact_parse_coverage(cov: dict | None) -> dict | None:
    keys = ("file_count", "parsed_records", "warning_skipped_lines", "unhandled_record_count",
            "ignored_metadata_count", "unhandled_record_types", "unrecognized_embedded_docs",
            "coverage_ratio", "has_unhandled_records")
    return {key: cov[key] for key in keys if key in cov} if cov else None


def _coverage(documents):
    stats = {doc["path"]: doc["parse_stats"] for doc in documents}.values()
    totals = {key: sum(s[key] for s in stats) for key in (
        "parsed_records", "non_empty_lines", "warning_skipped_lines",
        "empty_placeholder_records", "unrecognized_embedded_docs", "ignored_metadata_count")}
    unknown = sorted({t for s in stats for t in s["unhandled_record_types"]})
    count = sum(s["record_types"][t] for s in stats for t in s["unhandled_record_types"])
    unknown = sorted({t if re.fullmatch(r"[\w.-]+", t) else "未知类型" for t in unknown})
    parsed = totals["parsed_records"]
    ignored = totals["ignored_metadata_count"]
    warnings = totals["warning_skipped_lines"]
    recognized = max(0, parsed - count)
    denominator = parsed + warnings
    ratio = round(recognized / denominator, 6) if denominator else 1.0
    embedded = totals["unrecognized_embedded_docs"]
    embedded_types = sorted({dt for s in stats for dt in s["unrecognized_embedded_doc_types"]})
    return dict(totals, file_count=len(stats), unhandled_record_types=unknown,
                unrecognized_embedded_doc_types=embedded_types,
                unhandled_record_count=count, coverage_ratio=ratio,
                has_unhandled_records=bool(count or embedded),
                summary_zh=f"解析覆盖率 {ratio:.1%}：已识别 {recognized} 条（含非电气元数据 {ignored} 条）"
                           f"/ 未知类型 {count} 条 / 告警跳过 {warnings} 行"
                           + (f" / 未识别内嵌文档 {embedded} 个" if embedded else ""))


def _parse_log_pages(file_path: Path) -> list[ParsedLogDocument]:
    """Keep pages separate while sharing the container's embedded library."""
    doc = ParsedLogDocument(path=str(file_path))

    from collections import Counter
    from copy import deepcopy
    non_empty = placeholders = 0
    sub_docs: list[list[tuple[dict[str, Any], Any]]] = []
    current_rows: list[tuple[dict[str, Any], Any]] | None = None

    with file_path.open("r", encoding="utf-8-sig", errors="replace") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue

            non_empty += 1
            if "||" not in stripped:
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message="缺少 '||' 分隔符，已跳过该行")
                )
                continue

            outer_raw, inner_raw = stripped.split("||", 1)
            try:
                outer = _load_json(outer_raw)
            except (json.JSONDecodeError, RecursionError) as exc:
                msg = exc.msg if isinstance(exc, json.JSONDecodeError) else "JSON 嵌套层级过深"
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message=f"外层元数据 JSON 解析失败: {msg}")
                )
                continue

            if not isinstance(outer, dict) or "type" not in outer:
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message="外层元数据缺少有效的 'type' 字段")
                )
                continue

            rec_type = str(outer["type"])
            inner_clean = _strip_inner_line(inner_raw)

            # 官方容器格式允许 {"type":"ATTR",...}||| 形式的合法空载荷占位记录
            if not inner_clean:
                if rec_type == "DELETE_DOC":
                    if current_rows is None:
                        current_rows = []
                        sub_docs.append(current_rows)
                    current_rows.append((outer, ""))
                else:
                    placeholders += 1
                continue

            try:
                inner: Any = _load_json(inner_clean)
            except (json.JSONDecodeError, RecursionError) as exc:
                msg = exc.msg if isinstance(exc, json.JSONDecodeError) else "JSON 嵌套层级过深"
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message=f"内层载荷 JSON 解析失败: {msg}")
                )
                continue

            if (rec_type == "ATTR" and isinstance(inner, dict)
                    and (inner.get("key") or inner.get("name")) in ("Pin Number", "Pin Name", "Pin Type")
                    and isinstance(inner.get("value", inner.get("val")), (dict, list, bool))):
                doc.warnings.append(ParseWarning(file=str(file_path), line=line_no, message="引脚属性类型无效，已跳过"))
                continue
            # Reject invalid geometry before it can fall back to a false connection at (0, 0).
            if isinstance(inner, dict) and rec_type in (
                "CANVAS", "PIN", "COMPONENT", "LINE", "BUSENTRY", "ATTR", "NO_CONNECT", "NOCONNECT"
            ):
                coords = ("x", "y", "dotX", "dotY", "originX", "originY", "startX", "startY",
                          "endX", "endY", "x1", "y1", "x2", "y2", "dotX1", "dotY1", "dotX2",
                          "dotY2", "dx", "dy", "rotation")
                if any(not abs(_to_float(inner[k], math.nan)) <= 1e150
                       for k in coords if inner.get(k) not in (None, "")):
                    doc.warnings.append(ParseWarning(file=str(file_path), line=line_no,
                                                     message=f"{rec_type} 坐标或角度无效，已跳过"))
                    continue
            if rec_type == "DOCHEAD":
                current_rows = [(outer, inner)]
                sub_docs.append(current_rows)
            else:
                if current_rows is None:
                    current_rows = []
                    sub_docs.append(current_rows)
                current_rows.append((outer, inner))

    types = Counter(str(head["type"]) for rows in sub_docs for head, _ in rows)
    ignored_metadata_types = sorted(types.keys() & _KNOWN_IGNORED_METADATA_TYPES)
    doc.parse_stats = dict(non_empty_lines=non_empty, parsed_records=sum(types.values()),
                           empty_placeholder_records=placeholders, warning_skipped_lines=len(doc.warnings),
                           record_types=dict(sorted(types.items())),
                           ignored_metadata_types=ignored_metadata_types,
                           ignored_metadata_count=sum(types[t] for t in ignored_metadata_types),
                           unhandled_record_types=sorted(types.keys() - _ALL_KNOWN_RECORD_TYPES),
                           unrecognized_embedded_docs=0, unrecognized_embedded_doc_types=[])
    if not sub_docs:
        return [doc]

    pages = []
    embedded = []
    page_type = {".epcb2": "PCB", ".esch2": "SCH_PAGE"}.get(file_path.suffix.lower())
    if page_type:
        for rows in sub_docs:
            head, data = rows[0]
            if (head.get("type") == "DOCHEAD" and isinstance(data, dict)
                    and str(data.get("docType")).upper() == page_type):
                pages.append(rows)
            else:
                embedded.append(rows)
    if not pages:
        embedded, pages = sub_docs[:-1], sub_docs[-1:]

    doc.embedded_doc_count = len(embedded)
    embedded_types = set()
    for sub_rows in embedded:
        sym_entry = _parse_embedded_symbol(sub_rows)
        if sym_entry:
            sym_uuid, sym_info = sym_entry
            doc.embedded_symbols[sym_uuid] = sym_info
            continue
        dev_entry = _parse_embedded_device(sub_rows)
        if dev_entry:
            dev_uuid, dev_info = dev_entry
            doc.embedded_devices[dev_uuid] = dev_info
            continue
        fp_entry = _parse_embedded_footprint(sub_rows)
        if fp_entry:
            fp_uuid, fp_info = fp_entry
            doc.embedded_footprints[fp_uuid] = fp_info
        elif not any(head["type"] == "DELETE_DOC" for head, _ in sub_rows):
            doc.parse_stats["unrecognized_embedded_docs"] += 1
            head, data = sub_rows[0]
            dt = data.get("docType") if head.get("type") == "DOCHEAD" and isinstance(data, dict) else None
            embedded_types.add(dt if isinstance(dt, str) and re.fullmatch(r"[\w.-]+", dt) else "未知类型")
    doc.parse_stats["unrecognized_embedded_doc_types"] = sorted(embedded_types)

    result = []
    for rows in pages[:-1]:
        page = ParsedLogDocument(path=doc.path, parse_stats=deepcopy(doc.parse_stats), embedded_doc_count=doc.embedded_doc_count,
                                 embedded_symbols=doc.embedded_symbols, embedded_devices=doc.embedded_devices,
                                 embedded_footprints=doc.embedded_footprints)
        result.append(_parse_main_document(page, rows))
    result.append(_parse_main_document(doc, pages[-1]))
    return result


def _parse_main_document(doc: ParsedLogDocument, rows: list[tuple[dict[str, Any], Any]]) -> ParsedLogDocument:
    main_deleted, latest_state = _merge_subdoc_records(rows)
    if main_deleted:
        doc.deleted = True
        return doc

    records_by_type: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for (rec_type, norm_id), (ticket, outer, inner) in latest_state.items():
        if inner == "" or not isinstance(inner, dict):
            continue
        doc.records[f"{rec_type}:{norm_id}"] = {
            "type": rec_type,
            "id": outer.get("id", norm_id),
            "ticket": ticket,
            "data": inner,
        }
        records_by_type.setdefault(rec_type, []).append((norm_id, inner))

    for _, head_data in records_by_type.get("DOCHEAD", []):
        doc.doc_type = str(head_data.get("docType", doc.doc_type))
    for _, meta_data in records_by_type.get("META", []):
        doc.title = str(meta_data.get("title", doc.title))
    canvas_list = records_by_type.get("CANVAS", [])
    doc.y_axis_direction = "up" if (canvas_list and canvas_list[0][1].get("yAxisDirection") == "up") else "down"

    attr_map = _extract_attr_map(records_by_type)
    raw_comps = records_by_type.get("COMPONENT", [])
    doc.raw_component_count = len(raw_comps)

    global_net_ports: list[str] = []
    for comp_id, comp_data in raw_comps:
        inline_attrs = comp_data.get("attrs") if isinstance(comp_data.get("attrs"), dict) else {}
        comp_attr_rows = attr_map.get(comp_id, {})
        dev_uuid = str(comp_attr_rows.get("Device") or inline_attrs.get("Device") or "").strip()
        dev_info = doc.embedded_devices.get(dev_uuid) if dev_uuid else None

        merged_attrs: dict[str, Any] = {}
        if dev_info and isinstance(dev_info.get("attributes"), dict):
            merged_attrs.update(dev_info["attributes"])
        for src_attrs in (inline_attrs, comp_attr_rows):
            for ak, av in src_attrs.items():
                if av is None:
                    continue
                if isinstance(av, str) and not av.strip() and ak in merged_attrs and str(merged_attrs[ak] or "").strip():
                    continue
                merged_attrs[ak] = av

        cx = _to_float(comp_data.get("x"))
        cy = _to_float(comp_data.get("y"))
        rot = _to_float(comp_data.get("rotation"))
        is_mirror = bool(comp_data.get("isMirror", False))
        comp_raw_ydir = comp_data.get("yAxisDirection")
        comp_y_dir = comp_raw_ydir if comp_raw_ydir in ("up", "down") else doc.y_axis_direction
        sym_uuid = str(merged_attrs.get("Symbol") or "")
        part_id = str(comp_data.get("partId") or "")

        designator = str(comp_data.get("designator") or merged_attrs.get("Designator") or "").strip()
        device_name = _parse_device_name_json(merged_attrs.get("DeviceName"))
        sym_info = doc.embedded_symbols.get(sym_uuid)

        if _is_drawing_frame(merged_attrs, device_name, designator, sym_info=sym_info):
            width, height = (merged_attrs.get(k) for k in ("Width", "Height"))
            width = _to_float(width) if not isinstance(width, bool) else 0.0
            height = _to_float(height) if not isinstance(height, bool) else 0.0
            doc.drawing_frames.append({
                "id": comp_id, "device_name": device_name, "symbol_title": (sym_info or {}).get("title", ""),
                "symbol_uuid": sym_uuid, "x": cx, "y": cy, "rotation": rot,
                "is_mirror": is_mirror, "y_axis_direction": comp_y_dir,
                "size": merged_attrs.get("Size"), "page_size": merged_attrs.get("Page Size"),
                "width": width if width > 0 else None, "height": height if height > 0 else None,
                "blade_width": merged_attrs.get("Blade Width"), "part_bbox": (sym_info or {}).get("part_bbox"),
            })
            continue

        if _is_annotation_only_component(sym_info, merged_attrs, device_name, designator):
            continue

        if _is_short_bridge_component(sym_info, merged_attrs, device_name, designator):
            doc.short_bridges.append(
                {
                    "id": comp_id,
                    "designator": designator,
                    "name": device_name or str(merged_attrs.get("Name") or "Short-Symbol").strip(),
                    "x": cx,
                    "y": cy,
                    "rotation": rot,
                    "is_mirror": is_mirror,
                    "symbol_uuid": sym_uuid,
                    "part_id": part_id,
                    "y_axis_direction": comp_y_dir,
                }
            )
            continue

        # 电源/全局端口符号（无位号，优先读取 Global Net Name，缺失时对 docType:18/19 回退名称）
        global_net = str(merged_attrs.get("Global Net Name") or "").strip()
        if not designator:
            fallback_net = ""
            if not global_net and isinstance(sym_info, dict) and sym_info.get("meta_doc_type") in (18, 19):
                raw_flag_name = _resolve_template(
                    comp_data.get("name") or merged_attrs.get("Name"),
                    merged_attrs,
                )
                for cand_net in (
                    raw_flag_name,
                    device_name.strip(),
                    str(dev_info.get("title") or "").strip() if dev_info else "",
                ):
                    if cand_net and not _TEMPLATE_RE.match(cand_net) and not _HEX16_RE.match(cand_net):
                        fallback_net = cand_net
                        break
            net_str = global_net or fallback_net
            if net_str:
                global_net_ports.append(net_str)
                doc.net_flag_nodes.append({"id": comp_id, "net": net_str, "x": cx, "y": cy})
                continue

        raw_name = comp_data.get("name") or merged_attrs.get("Name") or merged_attrs.get("Device")
        name = _resolve_template(raw_name, merged_attrs)
        if not name or _TEMPLATE_RE.match(name) or _HEX16_RE.match(name):
            name = (
                str(merged_attrs.get("Manufacturer Part") or "").strip()
                or str(merged_attrs.get("Value") or "").strip()
                or device_name
                or (dev_info.get("title") if dev_info else "")
                or _extract_name_from_part_id(part_id, designator=designator)
            )
        elif _GENERIC_RF_BAND_RE.match(name):
            for cand_name in (
                str(merged_attrs.get("Manufacturer Part") or "").strip(),
                device_name.strip(),
                str(dev_info.get("title") or "").strip() if dev_info else "",
            ):
                if (
                    cand_name
                    and not _TEMPLATE_RE.match(cand_name)
                    and not _HEX16_RE.match(cand_name)
                    and not _GENERIC_RF_BAND_RE.match(cand_name)
                ):
                    name = cand_name
                    break

        raw_fp_candidates = (
            comp_data.get("footprint"),
            merged_attrs.get("Footprint"),
            merged_attrs.get("Supplier Footprint"),
            merged_attrs.get("FootprintName"),
        )
        footprint = ""
        resolved_fp_from_uuid = ""
        for cand in raw_fp_candidates:
            if isinstance(cand, (list, bool)):
                continue
            if isinstance(cand, dict) or str(cand or "").strip().startswith("{"):
                c_str = _parse_device_name_json(cand).strip()
                if not c_str or c_str.startswith("{"):
                    fp_uuid = _footprint_uuid(cand)
                    if not resolved_fp_from_uuid and fp_uuid in doc.embedded_footprints:
                        resolved_fp_from_uuid = doc.embedded_footprints[fp_uuid]["title"]
                    continue
            else:
                c_str = str(cand or "").strip()
            if not c_str:
                continue
            if _HEX16_RE.match(c_str) or c_str in doc.embedded_footprints:
                if not resolved_fp_from_uuid and c_str in doc.embedded_footprints:
                    resolved_fp_from_uuid = str(doc.embedded_footprints[c_str].get("title") or "").strip()
                continue
            footprint = c_str
            break
        if not footprint:
            direct_fp = doc.embedded_footprints.get(_footprint_uuid(comp_data.get("footprintUuid")), {})
            footprint = resolved_fp_from_uuid or direct_fp.get("title") or next(
                (v.strip() for v in raw_fp_candidates[:3] if isinstance(v, str) and _HEX16_RE.match(v.strip())), ""
            )
        raw_value = comp_data.get("value") or merged_attrs.get("Value")
        value_str = _resolve_template(raw_value, merged_attrs).strip()
        if _TEMPLATE_RE.match(value_str):
            value_str = ""
        lcsc_id = str(
            comp_data.get("lcscId")
            or merged_attrs.get("Supplier Part")
            or merged_attrs.get("LCSC")
            or ""
        ).strip()
        part_class = str(merged_attrs.get("JLCPCB Part Class") or "").strip()
        datasheet = str(merged_attrs.get("Datasheet") or "").strip()

        doc.components.append(
            ComponentSummary(
                id=comp_id,
                designator=designator,
                name=name,
                footprint=footprint,
                lcsc_id=lcsc_id,
                value=value_str,
                part_class=part_class,
                datasheet=datasheet,
                x=cx,
                y=cy,
                rotation=rot,
                is_mirror=is_mirror,
                symbol_uuid=sym_uuid,
                part_id=part_id,
                y_axis_direction=comp_y_dir,
                attributes=merged_attrs,
                raw=comp_data,
            )
        )

    wires = records_by_type.get("WIRE", [])
    doc.wire_count = len(wires)

    wire_net_by_id: dict[str, str] = {}
    wire_net_names: list[str] = []
    for wire_id, _ in wires:
        wire_attrs = attr_map.get(wire_id, {})
        net_name = str(wire_attrs.get("NET") or "").strip()
        if net_name:
            wire_net_by_id[wire_id] = net_name
            wire_net_names.append(net_name)

    valid_wire_ids = {wire_id for wire_id, _ in wires}
    buses = records_by_type.get("BUS", [])
    valid_bus_ids = {bus_id for bus_id, _ in buses}
    bus_net_by_id: dict[str, str] = {}
    for bus_id, _ in buses:
        bus_attrs = attr_map.get(bus_id, {})
        bus_net = str(bus_attrs.get("NET") or "").strip()
        if bus_net:
            bus_net_by_id[bus_id] = bus_net

    for _, line_data in records_by_type.get("LINE", []):
        group_id = str(line_data.get("lineGroup") or "")
        if group_id in valid_wire_ids:
            doc.wire_segments.append(
                {
                    "wire_id": group_id,
                    "net": wire_net_by_id.get(group_id, ""),
                    "start_x": _to_float(line_data.get("startX")),
                    "start_y": _to_float(line_data.get("startY")),
                    "end_x": _to_float(line_data.get("endX")),
                    "end_y": _to_float(line_data.get("endY")),
                }
            )
        elif group_id in valid_bus_ids:
            doc.bus_segments.append(
                {
                    "bus_id": group_id,
                    "net": bus_net_by_id.get(group_id, ""),
                    "start_x": _to_float(line_data.get("startX")),
                    "start_y": _to_float(line_data.get("startY")),
                    "end_x": _to_float(line_data.get("endX")),
                    "end_y": _to_float(line_data.get("endY")),
                }
            )

    for be_id, be_data in records_by_type.get("BUSENTRY", []):
        be_raw_ydir = be_data.get("yAxisDirection")
        be_y_dir = be_raw_ydir if be_raw_ydir in ("up", "down") else doc.y_axis_direction
        endpoints = _extract_bus_entry_endpoints(be_data, y_axis_direction=be_y_dir)
        if endpoints is None:
            continue
        sx, sy, ex, ey = endpoints
        doc.bus_entries.append(
            {
                "id": be_id,
                "bus_id": str(be_data.get("busId") or be_data.get("lineGroup") or ""),
                "net": str(attr_map.get(be_id, {}).get("NET") or "").strip(),
                "start_x": sx,
                "start_y": sy,
                "end_x": ex,
                "end_y": ey,
            }
        )

    for _, payload in records_by_type.get("ATTR", []):
        key = payload.get("key")
        if key == "_NETLABEL_" and payload.get("value"):
            val = str(payload["value"]).strip()
            if val:
                wire_net_names.append(val)
                doc.floating_net_labels.append(
                    {
                        "value": val,
                        "x": _to_float(payload.get("x")),
                        "y": _to_float(payload.get("y")),
                    }
                )
        elif str(key or "").strip().upper() == "NO_CONNECT":
            raw_val = payload.get("value")
            if raw_val is False or raw_val == 0 or str(raw_val).strip().lower() in {"no", "false", "0"}:
                continue
            parent_id = str(payload.get("parentId") or payload.get("componentId") or payload.get("belongTo") or "").strip()
            comp_id, pin_id = _parse_instance_pin_parent(parent_id)
            nx = _to_float(payload.get("x")) if payload.get("x") is not None else None
            ny = _to_float(payload.get("y")) if payload.get("y") is not None else None
            doc.no_connect_nodes.append(
                {
                    "parent_id": parent_id,
                    "comp_id": comp_id,
                    "pin_id": pin_id,
                    "x": nx,
                    "y": ny,
                }
            )

    for nc_type in ("NO_CONNECT", "NOCONNECT"):
        for _, nc_data in records_by_type.get(nc_type, []):
            parent_id = str(nc_data.get("parentId") or nc_data.get("pinId") or "").strip()
            comp_id, pin_id = _parse_instance_pin_parent(parent_id)
            nx = _to_float(nc_data.get("x")) if nc_data.get("x") is not None else None
            ny = _to_float(nc_data.get("y")) if nc_data.get("y") is not None else None
            doc.no_connect_nodes.append(
                {
                    "parent_id": parent_id,
                    "comp_id": comp_id,
                    "pin_id": pin_id,
                    "x": nx,
                    "y": ny,
                }
            )

    for _, data in records_by_type.get("NETLABEL", []):
        net_val = data.get("net") or data.get("name") or data.get("text")
        if net_val:
            wire_net_names.append(str(net_val))

    for _, data in records_by_type.get("PORT", []):
        port_val = data.get("net") or data.get("name") or data.get("text")
        if port_val:
            global_net_ports.append(str(port_val))

    doc.net_labels = _unique_preserve_order(wire_net_names)
    doc.ports = _unique_preserve_order(global_net_ports)
    return doc


def discover_child_projects(
    root_dir: Path,
    max_depth: int = 3,
    max_dirs: int = 300,
    limit: int = 30,
) -> list[dict[str, str]]:
    """广度优先扫描多工程父目录下的 .eprj3 子工程列表。"""
    if not root_dir.is_dir():
        return []

    discovered: list[dict[str, str]] = []
    queue: deque[tuple[Path, int]] = deque()
    try:
        children = sorted(root_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []

    for child in children:
        if child.is_dir() and child.name not in _SKIP_SCAN_DIRS and not child.name.startswith("."):
            queue.append((child, 1))

    visited_dirs = 0
    while queue and visited_dirs < max_dirs and len(discovered) < limit:
        sub, depth = queue.popleft()
        visited_dirs += 1

        try:
            index_files = sorted(sub.glob("*.eprj3"))
        except OSError:
            continue

        if index_files:
            idx_file = index_files[0]
            proj_name = sub.name
            try:
                raw_meta = _load_json(idx_file.read_text(encoding="utf-8-sig"))
                if isinstance(raw_meta, dict) and str(raw_meta.get("name") or "").strip():
                    proj_name = str(raw_meta["name"]).strip()
            except (OSError, ValueError):
                pass
            discovered.append(
                {
                    "name": proj_name,
                    "rel_path": str(sub.relative_to(root_dir)),
                    "project_dir": str(sub),
                    "index_file": str(idx_file),
                }
            )
            continue

        if depth < max_depth:
            try:
                sub_children = sorted(sub.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for nxt in sub_children:
                if nxt.is_dir() and nxt.name not in _SKIP_SCAN_DIRS and not nxt.name.startswith("."):
                    queue.append((nxt, depth + 1))

    discovered.sort(key=lambda item: item["rel_path"].lower())
    return discovered[:limit]


def _resolve_project_root(target: Path) -> tuple[Path, bool]:
    """解析工程根目录；若用户误选进子目录（如 sch/ 或 sch/MainSch/），自动向上查找工程根。"""
    if not target.exists():
        if is_epro2_path(target):
            raise FileNotFoundError(f"工程文件不存在: {target}")
        missing_root = target.parent if target.suffix.lower() == ".eprj3" else target
        raise FileNotFoundError(f"工程目录不存在: {missing_root}")

    root = target.parent if target.is_file() else target
    if not root.is_dir():
        raise FileNotFoundError(f"工程目录不存在: {root}")

    has_local_index = any(root.glob("*.eprj3"))
    has_local_sch = any(root.glob("sch/*/*.esch2"))
    if has_local_index or has_local_sch:
        return root, False

    parent = root.parent
    if parent != root and (any(parent.glob("*.eprj3")) or any(parent.glob("sch/*/*.esch2"))):
        return parent, True

    if parent != root and parent.name.lower() in {"sch", "pcb", "panel"}:
        grand = parent.parent
        if grand != parent and (any(grand.glob("*.eprj3")) or any(grand.glob("sch/*/*.esch2"))):
            return grand, True

    if target.is_dir():
        discovered = discover_child_projects(root)
        if discovered:
            raise MultiProjectParentError(root, discovered)

    return root, False


def _build_file_checklist(
    root_dir: Path,
    index_files: list[Path],
    esch_files: list[Path],
    epcb_files: list[Path],
) -> list[dict[str, Any]]:
    """基于真实硬盘文件构建 .eprj3 工程文件检查清单。"""
    sch_dir = root_dir / "sch"
    return [
        {
            "key": "index",
            "label": index_files[0].name if index_files else "*.eprj3",
            "desc": "工程索引文件（.eprj3）",
            "required": True,
            "exists": bool(index_files),
            "count": len(index_files),
            "status": "ok" if index_files else "missing",
        },
        {
            "key": "sch_dir",
            "label": "sch/",
            "desc": "原理图目录",
            "required": True,
            "exists": sch_dir.is_dir(),
            "count": 1 if sch_dir.is_dir() else 0,
            "status": "ok" if sch_dir.is_dir() else "missing",
        },
        {
            "key": "sch_files",
            "label": "sch/*/*.esch2",
            "desc": "原理图图页文件",
            "required": True,
            "exists": bool(esch_files),
            "count": len(esch_files),
            "status": "ok" if esch_files else "missing",
        },
        {
            "key": "pcb_files",
            "label": "pcb/*.epcb2",
            "desc": "PCB 板图文件（可选，缺少时跳过 PCB 检查）",
            "required": False,
            "exists": bool(epcb_files),
            "count": len(epcb_files),
            "status": "ok" if epcb_files else "optional_missing",
        },
    ]


def _redact_temp_root_in_result(result: dict[str, Any], tmp_root: Path, archive_path: Path) -> None:
    """将解包临时目录前缀替换为归档相对标识，防止临时绝对路径泄露到结果或报告。"""
    resolved_tmp = tmp_root.resolve()
    archive_label = archive_path.name

    def _rewrite(raw_path: Any) -> str:
        text = str(raw_path or "")
        if not text:
            return text
        try:
            rel = Path(text).resolve().relative_to(resolved_tmp)
            return f"{archive_label}::{rel.as_posix()}"
        except (OSError, ValueError):
            return text

    for group_key in ("schematics", "pcbs", "panels"):
        for doc in result.get(group_key) or []:
            if isinstance(doc, dict) and doc.get("path"):
                doc["path"] = _rewrite(doc["path"])
                for warn in doc.get("warnings", []):
                    warn["file"] = _rewrite(warn["file"])
    for warn in result.get("warnings") or []:
        if isinstance(warn, dict) and warn.get("file"):
            warn["file"] = _rewrite(warn["file"])


def _rank_active_boards(
    boards_profile: dict[str, Any],
    sch_name_to_board: dict[str, str],
    schematics: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    board_stats: dict[str, dict[str, Any]] = {}
    for b_uid, b_item in boards_profile.items():
        if not isinstance(b_item, dict):
            continue
        b_title = str(b_item.get("title") or b_uid).strip() or str(b_uid)
        raw_z = b_item.get("zIndex")
        z_idx = _to_float(raw_z, 999999.0)
        board_stats[str(b_uid)] = {
            "uuid": str(b_uid),
            "title": b_title,
            "zIndex": z_idx,
            "comp_count": 0,
            "sch_names": {s for s, bu in sch_name_to_board.items() if bu == b_uid},
        }

    for sch_item in schematics:
        b_uid = sch_item.get("board_uuid")
        if b_uid and b_uid in board_stats:
            board_stats[b_uid]["comp_count"] += len(sch_item.get("components") or [])

    active_boards = [b for b in board_stats.values() if b["comp_count"] > 0]
    active_boards.sort(key=lambda b: (-b["comp_count"], b["zIndex"], b["title"].lower()))
    return active_boards


def _parse_eprj3_directory(
    root_dir: Path,
    resolved_from_subdir: bool,
    board: str | None = None,
) -> dict[str, Any]:
    """解析已定位的 .eprj3 工程根目录（支持多 BOARD 工程单板隔离与指定板卡切换）。"""

    index_files = sorted(root_dir.glob("*.eprj3"))
    esch_files = sorted(root_dir.glob("sch/*/*.esch2"))
    epcb_files = sorted((root_dir / "pcb").rglob("*.epcb2"))
    epan_files = sorted(root_dir.glob("panel/*.epan2"))

    project_meta: dict[str, Any] = {}
    warnings: list[dict[str, Any]] = []

    if not index_files:
        warnings.append(
            asdict(
                ParseWarning(
                    file=str(root_dir),
                    line=0,
                    code="MISSING_INDEX_FILE",
                    message="未在工程根目录发现 *.eprj3 索引文件",
                )
            )
        )
    else:
        try:
            raw_meta = _load_json(index_files[0].read_text(encoding="utf-8-sig"))
            if isinstance(raw_meta, dict):
                project_meta = raw_meta
            else:
                project_meta = {"raw_index": raw_meta}
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            warnings.append(
                asdict(
                    ParseWarning(
                        file=str(index_files[0]),
                        line=1,
                        code="INVALID_INDEX_JSON",
                        message=f".eprj3 索引 JSON 解析失败: {exc.msg if isinstance(exc, json.JSONDecodeError) else exc}",
                    )
                )
            )

    profile = project_meta.get("profile") if isinstance(project_meta.get("profile"), dict) else {}
    boards_profile = profile.get("boards") if isinstance(profile.get("boards"), dict) else {}
    valid_boards = set(boards_profile.keys())
    sch_profile = profile.get("schematics") if isinstance(profile.get("schematics"), dict) else {}
    pcb_profile = profile.get("pcbs") if isinstance(profile.get("pcbs"), dict) else {}

    sch_name_to_board: dict[str, str] = {}
    bound_sch_titles: set[str] = set()
    for item in sch_profile.values():
        if not isinstance(item, dict):
            continue
        b_uid = str(item.get("board") or "").strip()
        s_name = str(item.get("name") or "").strip()
        if b_uid in valid_boards and s_name:
            bound_sch_titles.add(s_name)
            sch_name_to_board[s_name] = b_uid

    pcb_to_board: dict[str, str] = {}
    for key, item in pcb_profile.items():
        if not isinstance(item, dict):
            continue
        owner = str(item.get("board") or item.get("boardUuid") or item.get("boardId") or "").strip()
        if owner in valid_boards:
            for alias in (key, item.get("uuid"), item.get("id"), item.get("title"), item.get("name")):
                if alias:
                    pcb_to_board[str(alias).strip()] = owner

    schematics: list[dict[str, Any]] = []
    pcbs: list[dict[str, Any]] = []
    panels: list[dict[str, Any]] = []

    for esch_file in esch_files:
        sch_dir_name = esch_file.parent.name
        for parsed in _parse_log_pages(esch_file):
            warnings.extend(asdict(w) for w in parsed.warnings)
            if parsed.deleted:
                continue
            if bound_sch_titles and sch_dir_name not in bound_sch_titles and not parsed.components:
                continue
            sch_dict = {"schematic": sch_dir_name, **parsed.to_dict()}
            if sch_dir_name in sch_name_to_board:
                sch_dict["board_uuid"] = sch_name_to_board[sch_dir_name]
            schematics.append(sch_dict)

    for epcb_file in epcb_files:
        for parsed in _parse_log_pages(epcb_file):
            warnings.extend(asdict(w) for w in parsed.warnings)
            if parsed.deleted:
                continue
            head = next((rec["data"] for rec in parsed.records.values() if rec["type"] == "DOCHEAD"), {})
            # Prefer the document UUID. Several pages may share a filename or title.
            matched_board = (pcb_to_board.get(str(head.get("uuid") or ""))
                             or pcb_to_board.get(parsed.title.strip()) or pcb_to_board.get(epcb_file.stem))
            if pcb_to_board and not matched_board and not parsed.components and not any(
                rec["type"] == "PAD_NET" for rec in parsed.records.values()
            ):
                continue
            pcb_dict = parsed.to_dict()
            if matched_board:
                pcb_dict["board_uuid"] = matched_board
            pcbs.append(pcb_dict)

    for epan_file in epan_files:
        parsed = parse_log_document(epan_file)
        warnings.extend(asdict(w) for w in parsed.warnings)
        if not parsed.deleted:
            panels.append(parsed.to_dict())

    # 多 BOARD 隔离与按板卡名称/UUID 选择
    active_boards = _rank_active_boards(boards_profile, sch_name_to_board, schematics)
    available_boards: list[str] = []
    seen_board_titles: set[str] = set()
    for b in active_boards:
        if b["title"] not in seen_board_titles:
            seen_board_titles.add(b["title"])
            available_boards.append(b["title"])

    selected_board_entry: dict[str, Any] | None = None
    if board is not None and str(board).strip():
        # PCB-only projects can have named boards without populated schematics.
        if not active_boards and pcbs:
            active_boards = [
                dict(uuid=uid, title=str(item.get("title") or uid), sch_names=set())
                for uid, item in boards_profile.items() if isinstance(item, dict)
            ]
            available_boards = [b["title"] for b in active_boards]
        want_board = str(board).strip().lower()
        for b in active_boards:
            if (
                b["title"].lower() == want_board
                or b["uuid"].lower() == want_board
                or any(sn.lower() == want_board for sn in b["sch_names"])
            ):
                selected_board_entry = b
                break
        if selected_board_entry is None:
            hint_boards = ", ".join(available_boards) if available_boards else "无多板定义"
            raise ValueError(f"未在工程中找到指定板卡 '{board}'（可选板卡: {hint_boards}）")
    elif active_boards:
        selected_board_entry = active_boards[0]

    selected_board: str | None = None
    if selected_board_entry is not None:
        sel_uuid = selected_board_entry["uuid"]
        selected_board = selected_board_entry["title"]
        schematics = [s for s in schematics if s.get("board_uuid") == sel_uuid]
        sel_pcbs = [p for p in pcbs if p.get("board_uuid") == sel_uuid]
        pcbs = sel_pcbs

    total_components = sum(len(s.get("components") or []) for s in schematics)
    has_index = bool(index_files)
    has_schematics = len(schematics) > 0
    has_pcb = len(pcbs) > 0
    pcb_skipped = has_schematics and not has_pcb
    is_orphan_index = bool(has_index and not has_schematics)

    if is_orphan_index:
        warnings.append(
            asdict(
                ParseWarning(
                    file=str(index_files[0]),
                    line=0,
                    code="ORPHAN_INDEX_FILE",
                    message=(
                        f"检测到当前 .eprj3（{index_files[0].name}）缺少同目录配套原理图文件"
                        "（sch/*/*.esch2，器件数为 0），请保留完整工程文件夹后再打开"
                    ),
                )
            )
        )
        health_status = "incomplete"
        summary_zh = "检测到当前 .eprj3 缺少同目录配套原理图文件，请保留完整工程文件夹后再打开"
    elif not has_schematics:
        warnings.append(
            asdict(
                ParseWarning(
                    file=str(root_dir),
                    line=0,
                    code="MISSING_SCHEMATIC_FILES",
                    message="未在 sch/ 目录找到任何有效 .esch2 原理图图纸（器件数为 0），请确认选择了完整工程文件夹",
                )
            )
        )
        health_status = "incomplete"
        summary_zh = "未在当前目录找到有效的 .esch2 原理图图纸"
    elif total_components == 0:
        warnings.append(
            asdict(
                ParseWarning(
                    file=str(root_dir),
                    line=0,
                    code="EMPTY_SCHEMATIC",
                    message="已读取原理图图页，但未解析出任何有效电路器件（器件数为 0）",
                )
            )
        )
        health_status = "no_components"
        summary_zh = "已读到原理图图纸，但未解析出任何电路器件"
    else:
        health_status = "ok"
        summary_zh = "工程目录完整（当前仅含原理图，将跳过 PCB 检查）" if pcb_skipped else "工程目录与图纸完整"

    from .evidence import compute_root_fingerprint
    file_checklist = _build_file_checklist(root_dir, index_files, esch_files, epcb_files)
    project_health = {
        "status": health_status,
        "is_orphan_index": is_orphan_index,
        "has_index": has_index,
        "has_schematics": has_schematics,
        "has_pcb": has_pcb,
        "pcb_skipped": pcb_skipped,
        "schematic_file_count": len(schematics),
        "pcb_file_count": len(pcbs),
        "total_components": total_components,
        "summary_zh": summary_zh,
    }

    return {
        "evidence_fingerprint": compute_root_fingerprint(root_dir),
        "parse_coverage": _coverage(schematics + pcbs + panels),
        "project_root": str(root_dir),
        "index_file": str(index_files[0]) if index_files else None,
        "resolved_from_subdir": resolved_from_subdir,
        "selected_board": selected_board,
        "available_boards": available_boards,
        "project_meta": project_meta,
        "schematics": schematics,
        "pcbs": pcbs,
        "panels": panels,
        "file_checklist": file_checklist,
        "project_health": project_health,
        "warnings": warnings,
    }


def parse_eprj3_project(project_path: str | Path, board: str | None = None) -> dict[str, Any]:
    """扫描并解析 .eprj3 文件夹工程或原生 .epro2 / .epru 归档，返回结构化工程摘要、文件清单与告警。"""
    target = Path(project_path)
    raise_if_legacy_project_path(target)
    if is_epro2_path(target):
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"工程文件不存在: {target}")
        from .evidence import _open_project_root
        with _open_project_root(target) as tmp_root:
            result = _parse_eprj3_directory(tmp_root, resolved_from_subdir=False, board=board)
            _redact_temp_root_in_result(result, tmp_root, target)
            result["project_root"] = str(target)
            result["index_file"] = str(target)
            result["source_format"] = target.suffix.lower().lstrip(".")
            return result

    root_dir, resolved_from_subdir = _resolve_project_root(target)
    return _parse_eprj3_directory(root_dir, resolved_from_subdir=resolved_from_subdir, board=board)
