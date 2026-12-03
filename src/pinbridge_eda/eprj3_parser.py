"""嘉立创EDA专业版 .eprj3 文件夹工程与 V3/V4 最终一致性日志文档解析器。

格式依据本地官方文档及官方参考仓库 easyeda/easyeda-eprj3-skill/docs/format-reference.md：
- 一个 .esch2 / .epcb2 / .epan2 容器由多个 DOCHEAD 子文档拼接组成，最后一个为主文档（SCH_PAGE / PCB / PANEL）
- 每行格式：{"type","id","ticket"}||{...}|，切分只按第一个 '||' 进行
- 空体行（如 {"type":"ATTR",...}|||）为合法占位记录；内层为 ""（即 ||""|）表示删除该 (type, id) 记录；DELETE_DOC 表示整文档删除
- 同一子文档内同 (type, id) 保留 ticket 最大的记录
- 器件名称支持 ={Value} / ={Manufacturer Part} 模板求值，封装回退 Supplier Footprint，导线网络来自 WIRE 挂载 ATTR(key='NET')
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_TEMPLATE_RE = re.compile(r"^=\{(.+?)\}$")


@dataclass
class ParseWarning:
    """解析过程中发现的格式告警或损坏行诊断信息。"""

    file: str
    line: int
    message: str


@dataclass
class ComponentSummary:
    """从原理图解析出的真实器件及挂载属性摘要。"""

    id: str
    designator: str = ""
    name: str = ""
    footprint: str = ""
    lcsc_id: str = ""
    part_class: str = ""
    datasheet: str = ""
    attributes: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedLogDocument:
    """单个 V3/V4 日志容器文档（.esch2 / .epcb2 / .epan2）主文档解析结果。"""

    path: str
    doc_type: str = ""
    title: str = ""
    deleted: bool = False
    embedded_doc_count: int = 0
    raw_component_count: int = 0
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
    """从 COMPONENT.attrs.DeviceName JSON 字符串中提取器件名称。"""
    if not raw_device_name:
        return ""
    if isinstance(raw_device_name, dict):
        return str(raw_device_name.get("name") or "")
    if isinstance(raw_device_name, str):
        try:
            obj = json.loads(raw_device_name)
            if isinstance(obj, dict):
                return str(obj.get("name") or "")
        except json.JSONDecodeError:
            return raw_device_name
    return ""


def _is_drawing_frame(attrs: dict[str, Any], device_name: str, designator: str) -> bool:
    """判断 COMPONENT 是否为图纸边框而非真实电路器件。"""
    if designator:
        return False
    if device_name.startswith("Drawing-Symbol"):
        return True
    return "Page Size" in attrs and "@Schematic Name" in attrs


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


def parse_log_document(path: str | Path) -> ParsedLogDocument:
    """解析单个 V3/V4 日志容器文档并应用按 DOCHEAD 分段、ticket 合并与删除规则。"""
    file_path = Path(path)
    doc = ParsedLogDocument(path=str(file_path))

    sub_docs: list[list[tuple[dict[str, Any], Any]]] = []
    current_rows: list[tuple[dict[str, Any], Any]] | None = None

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
            inner_clean = _strip_inner_line(inner_raw)

            # 官方容器格式允许 {"type":"ATTR",...}||| 形式的合法空载荷占位记录
            if not inner_clean:
                if rec_type == "DELETE_DOC":
                    if current_rows is None:
                        current_rows = []
                        sub_docs.append(current_rows)
                    current_rows.append((outer, ""))
                continue

            try:
                inner: Any = json.loads(inner_clean)
            except json.JSONDecodeError as exc:
                doc.warnings.append(
                    ParseWarning(file=str(file_path), line=line_no, message=f"内层载荷 JSON 解析失败: {exc.msg}")
                )
                continue

            if rec_type == "DOCHEAD":
                current_rows = [(outer, inner)]
                sub_docs.append(current_rows)
            else:
                if current_rows is None:
                    current_rows = []
                    sub_docs.append(current_rows)
                current_rows.append((outer, inner))

    if not sub_docs:
        return doc

    doc.embedded_doc_count = max(0, len(sub_docs) - 1)
    # 最后一个子文档为该容器的主文档（如 SCH_PAGE / PCB / PANEL）
    main_deleted, latest_state = _merge_subdoc_records(sub_docs[-1])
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

    attr_map: dict[str, dict[str, Any]] = {}
    for _, payload in records_by_type.get("ATTR", []):
        parent_id = payload.get("parentId") or payload.get("componentId") or payload.get("belongTo")
        key = payload.get("key") or payload.get("name")
        if parent_id and key:
            attr_map.setdefault(str(parent_id), {})[str(key)] = payload.get("value", payload.get("val", ""))

    raw_comps = records_by_type.get("COMPONENT", [])
    doc.raw_component_count = len(raw_comps)

    global_net_ports: list[str] = []
    for comp_id, comp_data in raw_comps:
        merged_attrs: dict[str, Any] = {}
        inline_attrs = comp_data.get("attrs")
        if isinstance(inline_attrs, dict):
            merged_attrs.update(inline_attrs)
        merged_attrs.update(attr_map.get(comp_id, {}))

        designator = str(comp_data.get("designator") or merged_attrs.get("Designator") or "").strip()
        device_name = _parse_device_name_json(merged_attrs.get("DeviceName"))

        if _is_drawing_frame(merged_attrs, device_name, designator):
            continue

        # 电源/全局端口符号（无位号，挂载 Global Net Name）
        global_net = merged_attrs.get("Global Net Name")
        if not designator and global_net:
            global_net_ports.append(str(global_net))
            continue

        raw_name = comp_data.get("name") or merged_attrs.get("Name") or merged_attrs.get("Device")
        name = _resolve_template(raw_name, merged_attrs)
        if not name or _TEMPLATE_RE.match(name):
            name = (
                str(merged_attrs.get("Manufacturer Part") or "").strip()
                or str(merged_attrs.get("Value") or "").strip()
                or device_name
            )

        footprint = str(
            comp_data.get("footprint")
            or merged_attrs.get("Footprint")
            or merged_attrs.get("Supplier Footprint")
            or ""
        ).strip()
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
                part_class=part_class,
                datasheet=datasheet,
                attributes=merged_attrs,
                raw=comp_data,
            )
        )

    wires = records_by_type.get("WIRE", [])
    doc.wire_count = len(wires)

    wire_net_names: list[str] = []
    for wire_id, _ in wires:
        wire_attrs = attr_map.get(wire_id, {})
        net_name = wire_attrs.get("NET")
        if net_name:
            wire_net_names.append(str(net_name))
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
