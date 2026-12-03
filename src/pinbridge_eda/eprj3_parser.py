"""嘉立创EDA专业版 .eprj3 文件夹工程与 V3 最终一致性日志文档解析器。

格式依据本地官方文档 docs/easyeda-format.md 与 docs/eprj3-intro.md：
- 每行格式：{"type","id","ticket"}||{...}|
- 删除语义：内层为 ""（空串）表示删除该 (type, id) 记录；文档含 DELETE_DOC 表示整文档删除
- 最终一致性：同 (type, id) 保留 ticket 最大的记录
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ParseWarning:
    """解析过程中发现的格式告警或损坏行诊断信息。"""

    file: str
    line: int
    message: str


@dataclass
class ComponentSummary:
    """从原理图解析出的器件及挂载属性摘要。"""

    id: str
    designator: str = ""
    name: str = ""
    footprint: str = ""
    lcsc_id: str = ""
    attributes: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedLogDocument:
    """单个 V3 日志文档（.esch2 / .epcb2 / .epan2 等）解析结果。"""

    path: str
    doc_type: str = ""
    title: str = ""
    deleted: bool = False
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    components: list[ComponentSummary] = field(default_factory=list)
    net_labels: list[str] = field(default_factory=list)
    ports: list[str] = field(default_factory=list)
    wire_count: int = 0
    warnings: list[ParseWarning] = field(default_factory=list)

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


def _extract_attr_map(records_by_type: dict[str, list[tuple[str, dict[str, Any]]]]) -> dict[str, dict[str, Any]]:
    """按父图元 ID 聚合 ATTR 记录键值对。"""
    attr_map: dict[str, dict[str, Any]] = {}
    for _, payload in records_by_type.get("ATTR", []):
        parent_id = payload.get("parentId") or payload.get("componentId") or payload.get("belongTo")
        key = payload.get("key") or payload.get("name")
        if parent_id and key:
            attr_map.setdefault(str(parent_id), {})[str(key)] = payload.get("value", payload.get("val", ""))
    return attr_map


def parse_log_document(path: str | Path) -> ParsedLogDocument:
    """解析单个 V3 日志文档并应用 ticket 合并与删除规则。"""
    file_path = Path(path)
    doc = ParsedLogDocument(path=str(file_path))

    # key: (type, normalized_id) -> (ticket, seq, outer, inner_payload_or_none)
    latest_state: dict[tuple[str, str], tuple[int, int, dict[str, Any], Any]] = {}

    with file_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue

            if "||" not in stripped:
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message="缺少 '||' 分隔符，已跳过该行")
                )
                continue

            outer_raw, inner_raw = stripped.split("||", 1)
            try:
                outer = json.loads(outer_raw)
            except json.JSONDecodeError as exc:
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message=f"外层元数据 JSON 解析失败: {exc.msg}")
                )
                continue

            if not isinstance(outer, dict) or "type" not in outer:
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message="外层元数据缺少有效的 'type' 字段")
                )
                continue

            rec_type = str(outer["type"])
            if rec_type == "DELETE_DOC":
                doc.deleted = True
                continue

            inner_clean = _strip_inner_line(inner_raw)
            if not inner_clean:
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message="内层数据为空且非标准删除格式")
                )
                continue

            try:
                inner: Any = json.loads(inner_clean)
            except json.JSONDecodeError as exc:
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message=f"内层载荷 JSON 解析失败: {exc.msg}")
                )
                continue

            ticket_val = outer.get("ticket", 0)
            ticket = ticket_val if isinstance(ticket_val, int) else 0
            norm_id = _normalize_id(outer.get("id"), rec_type)
            state_key = (rec_type, norm_id)

            prev = latest_state.get(state_key)
            if prev is None or ticket >= prev[0]:
                latest_state[state_key] = (ticket, line_no, outer, inner)

    if doc.deleted:
        return doc

    records_by_type: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for (rec_type, norm_id), (ticket, _, outer, inner) in latest_state.items():
        # 内层为空字符串 "" 代表该条记录已被删除（墓碑）
        if inner == "":
            continue
        if not isinstance(inner, dict):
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

    attr_map = _extract_attr_map(records_by_type)
    for comp_id, comp_data in records_by_type.get("COMPONENT", []):
        attrs = dict(attr_map.get(comp_id, {}))
        designator = str(comp_data.get("designator") or attrs.get("Designator") or "")
        name = str(comp_data.get("name") or attrs.get("Name") or attrs.get("Device") or "")
        footprint = str(comp_data.get("footprint") or attrs.get("Footprint") or "")
        lcsc_id = str(comp_data.get("lcscId") or attrs.get("Supplier Part") or attrs.get("LCSC") or "")
        doc.components.append(
            ComponentSummary(
                id=comp_id,
                designator=designator,
                name=name,
                footprint=footprint,
                lcsc_id=lcsc_id,
                attributes=attrs,
                raw=comp_data,
            )
        )

    doc.wire_count = len(records_by_type.get("WIRE", []))
    doc.net_labels = [
        str(data.get("net") or data.get("name") or data.get("text") or "")
        for _, data in records_by_type.get("NETLABEL", [])
    ]
    doc.ports = [
        str(data.get("net") or data.get("name") or data.get("text") or "")
        for _, data in records_by_type.get("PORT", [])
    ]
    return doc


def parse_eprj3_project(project_path: str | Path) -> dict[str, Any]:
    """扫描并解析整个 .eprj3 文件夹工程，返回结构化工程摘要与告警。"""
    target = Path(project_path)
    root_dir = target.parent if target.is_file() else target
    if not root_dir.is_dir():
        raise FileNotFoundError(f"工程目录不存在: {root_dir}")

    index_files = sorted(root_dir.glob("*.eprj3"))
    project_meta: dict[str, Any] = {}
    warnings: list[dict[str, Any]] = []

    if not index_files:
        warnings.append(asdict(ParseWarning(file=str(root_dir), line=0, message="未在根目录发现 *.eprj3 索引文件")))
    else:
        try:
            project_meta = json.loads(index_files[0].read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            warnings.append(
                asdict(ParseWarning(file=str(index_files[0]), line=1, message=f".eprj3 索引 JSON 解析失败: {exc.msg}"))
            )

    schematics: list[dict[str, Any]] = []
    pcbs: list[dict[str, Any]] = []
    panels: list[dict[str, Any]] = []

    for esch_file in sorted(root_dir.glob("sch/*/*.esch2")):
        parsed = parse_log_document(esch_file)
        warnings.extend(asdict(w) for w in parsed.warnings)
        if not parsed.deleted:
            schematics.append({"schematic": esch_file.parent.name, **parsed.to_dict()})

    for epcb_file in sorted(root_dir.glob("pcb/*.epcb2")):
        parsed = parse_log_document(epcb_file)
        warnings.extend(asdict(w) for w in parsed.warnings)
        if not parsed.deleted:
            pcbs.append(parsed.to_dict())

    for epan_file in sorted(root_dir.glob("panel/*.epan2")):
        parsed = parse_log_document(epan_file)
        warnings.extend(asdict(w) for w in parsed.warnings)
        if not parsed.deleted:
            panels.append(parsed.to_dict())

    return {
        "project_root": str(root_dir),
        "index_file": str(index_files[0]) if index_files else None,
        "project_meta": project_meta,
        "schematics": schematics,
        "pcbs": pcbs,
        "panels": panels,
        "warnings": warnings,
    }
