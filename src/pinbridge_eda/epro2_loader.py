"""嘉立创EDA专业版 .epro2 / .epru 工程压缩包原生安全加载与无损展开器。

格式说明：
- .epro2 为标准 ZIP 归档，内部通常包含 <project>.epru（V3/V4 多文档日志流）与 project2.json（工程元信息）；
- 本模块在系统临时目录中将 .epru 无损展开为标准 .eprj3 目录结构并在上下文退出时自动清理，
  全程不污染当前工作目录或原工程所在目录；
- 内置 Zip Slip 路径穿越校验、ZIP 炸弹/超大文件拦截、加密包拦截与损坏格式结构化中文提示。
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import stat
import struct
import tempfile
import zipfile
import zlib
from itertools import chain
from pathlib import Path
from typing import Any, Iterator

MAX_EPRO2_ARCHIVE_BYTES = 120 * 1024 * 1024
MAX_EPRO2_ENTRIES = 2000
MAX_EPRO2_TOTAL_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_EPRO2_SINGLE_FILE_BYTES = 128 * 1024 * 1024
MAX_EPRO2_COMPRESSION_RATIO = 100.0
_RATIO_CHECK_MIN_UNCOMPRESSED_BYTES = 10 * 1024 * 1024
_READ_CHUNK_BYTES = 1024 * 1024

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


class Epro2FormatError(ValueError):
    """读取或解包 .epro2 / .epru 工程失败时抛出的结构化中文异常。"""

    def __init__(self, message: str, code: str = "EPRO2_CORRUPTED") -> None:
        self.code = str(code or "EPRO2_CORRUPTED")
        super().__init__(message)


def is_epro2_path(path: str | Path) -> bool:
    """判断路径后缀是否为 .epro2 或 .epru（不区分大小写）。"""
    return Path(path).suffix.lower() in {".epro2", ".epru"}


LEGACY_EPRO_MESSAGE = (
    "检测到旧版嘉立创专业版 V2 .epro 文件，当前仅支持 V3/V4 .eprj3 文件夹与 .epro2 工程包，"
    "请在嘉立创 EDA 专业版中另存为 .epro2 或 .eprj3 后重试。"
)
LEGACY_EPRJ2_MESSAGE = (
    "检测到嘉立创专业版本地单文件 .eprj2（SQLite 格式），当前仅支持 .eprj3 工程文件夹与 .epro2/.epru 归档包；"
    "请在嘉立创 EDA 专业版中执行“文件 → 导出 → 嘉立创EDA(专业版)工程（.epro2）”后重试。"
)


def is_legacy_epro_path(path: str | Path) -> bool:
    """判断路径后缀是否为旧版 V2 单文件 .epro（不区分大小写）。"""
    return Path(path).suffix.lower() == ".epro"


def is_legacy_eprj2_path(path: str | Path) -> bool:
    """判断路径后缀是否为旧版 V2 本地 SQLite 单文件 .eprj2（不区分大小写）。"""
    return Path(path).suffix.lower() == ".eprj2"


def raise_if_legacy_project_path(path: str | Path) -> None:
    """拦截不支持的旧版 .epro / .eprj2 单文件并抛出带人话指引的结构化异常。"""
    if is_legacy_epro_path(path):
        raise Epro2FormatError(LEGACY_EPRO_MESSAGE, code="LEGACY_EPRO_UNSUPPORTED")
    if is_legacy_eprj2_path(path):
        raise Epro2FormatError(LEGACY_EPRJ2_MESSAGE, code="LEGACY_EPRJ2_UNSUPPORTED")


def _load_json(text: str) -> Any:
    """Apply the same limits before copying, re-encoding or indexing any log payload."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise
    except (ValueError, RecursionError) as exc:
        raise json.JSONDecodeError("JSON 数值或嵌套层级超限", text, 0) from exc
    check_escapes = "\\u" in text
    stack = [(value, 0)]
    while stack:
        obj, depth = stack.pop()
        if isinstance(obj, (list, dict)):
            if depth > 128:
                raise json.JSONDecodeError("JSON 嵌套层级过深", text, 0)
            children = obj.values() if isinstance(obj, dict) else obj
            if check_escapes:
                strings = chain(obj, children) if isinstance(obj, dict) else children
                if any(isinstance(s, str) and re.search(r"[\ud800-\udfff]", s) for s in strings):
                    raise json.JSONDecodeError("JSON 字符串包含无效代理码", text, 0)
            for child in children:
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))
                elif isinstance(child, float) and not math.isfinite(child):
                    raise json.JSONDecodeError("JSON 含非有限数值", text, 0)
        elif isinstance(obj, float) and not math.isfinite(obj):
            raise json.JSONDecodeError("JSON 含非有限数值", text, 0)
    return value


def _footprint_uuid(value: Any) -> str:
    """Accept a bare reference, a footprint object or its JSON string."""
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            value = _load_json(value)
        except json.JSONDecodeError:
            return ""
    if isinstance(value, dict):
        value = value.get("uuid")
    return value.strip() if isinstance(value, str) else ""


def _validate_zip_entry_name(name: str) -> None:
    """校验 ZIP 条目名称是否存在路径穿越（Zip Slip）、绝对路径或空字节风险。"""
    raw = str(name or "")
    if not raw or "\x00" in raw:
        raise Epro2FormatError(
            "检测到非法的 .epro2 归档条目名称（含空名称或空字节），已拒绝读取。",
            code="EPRO2_ZIP_SLIP",
        )
    if raw.startswith(("/", "\\")) or _WIN_DRIVE_RE.match(raw):
        raise Epro2FormatError(
            f"检测到 .epro2 归档包含绝对路径条目（{raw}），已触发安全拦截。",
            code="EPRO2_ZIP_SLIP",
        )
    parts = re.split(r"[/\\]+", raw)
    if any(part == ".." or _WIN_DRIVE_RE.match(part) for part in parts):
        raise Epro2FormatError(
            f"检测到 .epro2 归档包含路径穿越条目（{raw}），已触发 Zip Slip 安全拦截。",
            code="EPRO2_ZIP_SLIP",
        )


def _read_zip_member_bounded(zf: zipfile.ZipFile, info: zipfile.ZipInfo, max_bytes: int) -> bytes:
    """分块流式读取 ZIP 条目并严格限制解压上限，拦截加密与损坏数据流。"""
    if info.flag_bits & 0x1:
        raise Epro2FormatError(
            "该 .epro2 工程压缩包已设置密码加密，暂不支持直接解析；请在嘉立创EDA专业版中导出无密码的 .epro2 或 .eprj3 文件夹工程。",
            code="EPRO2_ENCRYPTED",
        )

    chunks: list[bytes] = []
    total_read = 0
    try:
        with zf.open(info, "r") as stream:
            while True:
                chunk = stream.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                total_read += len(chunk)
                if total_read > max_bytes:
                    limit_mb = max_bytes // (1024 * 1024)
                    raise Epro2FormatError(
                        f".epro2 内部文件 {info.filename} 实际解压体积超过安全上限（>{limit_mb} MB），已中止读取。",
                        code="EPRO2_TOO_LARGE",
                    )
                chunks.append(chunk)
    except Epro2FormatError:
        raise
    except RuntimeError as exc:
        msg_low = str(exc).lower()
        if "encrypt" in msg_low or "password" in msg_low:
            raise Epro2FormatError(
                "该 .epro2 工程压缩包已设置密码加密，暂不支持直接解析；请在嘉立创EDA专业版中导出无密码的 .epro2 或 .eprj3 文件夹工程。",
                code="EPRO2_ENCRYPTED",
            ) from exc
        raise Epro2FormatError(
            f".epro2 压缩包内容损坏或压缩方式不受支持（{info.filename}）：{exc}",
            code="EPRO2_CORRUPTED",
        ) from exc
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
        raise Epro2FormatError(
            f".epro2 压缩包数据损坏（{info.filename}），无法正常解压：{exc}",
            code="EPRO2_CORRUPTED",
        ) from exc

    return b"".join(chunks)


def _validate_raw_zip_names(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo]) -> None:
    """只读实际条目的文件名字段，避免 ZipInfo.filename 在 NUL 处截断。"""
    fp = zf.fp
    if fp is None:
        raise Epro2FormatError(".epro2 归档已关闭。")

    def check_name(length: int) -> bytes:
        name = fp.read(length)
        if len(name) != length:
            raise Epro2FormatError(".epro2 归档文件名不完整。")
        if b"\x00" in name:
            raise Epro2FormatError(".epro2 归档文件名含空字节。", code="EPRO2_ZIP_SLIP")
        return name

    # zipfile 已解析 Zip64 和前置数据偏移。按中央目录顺序读取，跳过扩展字段和注释。
    position = fp.tell()
    try:
        fp.seek(zf.start_dir)
        names = []
        for _ in infos:
            header = fp.read(zipfile.sizeCentralDir)
            if len(header) != zipfile.sizeCentralDir or not header.startswith(zipfile.stringCentralDir):
                raise Epro2FormatError(".epro2 中央目录条目损坏。")
            name_len, extra_len, comment_len = struct.unpack_from("<HHH", header, 28)
            names.append(check_name(name_len))
            fp.seek(extra_len + comment_len, 1)

        for info, name in zip(infos, names):
            if not 0 <= info.header_offset <= zf.start_dir - zipfile.sizeFileHeader:
                raise Epro2FormatError(".epro2 本地文件头偏移越界。")
            fp.seek(info.header_offset)
            header = fp.read(zipfile.sizeFileHeader)
            if len(header) != zipfile.sizeFileHeader or not header.startswith(zipfile.stringFileHeader):
                raise Epro2FormatError(".epro2 本地文件头损坏。")
            name_len, extra_len = struct.unpack_from("<HH", header, 26)
            if fp.tell() + name_len + extra_len > zf.start_dir:
                raise Epro2FormatError(".epro2 本地文件头长度越界。")
            if check_name(name_len) != name:
                raise Epro2FormatError(".epro2 本地文件名与中央目录不一致。")
            flags, method = struct.unpack_from("<HH", header, 6)
            if flags & 1:
                raise Epro2FormatError(".epro2 本地文件头标记为加密。", code="EPRO2_ENCRYPTED")
            if method != info.compress_type or fp.tell() + extra_len + info.compress_size > zf.start_dir:
                raise Epro2FormatError(".epro2 压缩方式不一致或文件数据越界。")
            # Streaming writers put sizes in a data descriptor. ZIP64 uses sentinels.
            if not flags & 8:
                crc, compressed, size = struct.unpack_from("<III", header, 14)
                if (crc != info.CRC or compressed not in (info.compress_size, 0xFFFFFFFF)
                        or size not in (info.file_size, 0xFFFFFFFF)):
                    raise Epro2FormatError(".epro2 本地文件大小或校验码与中央目录不一致。")
    finally:
        fp.seek(position)


def _validate_epro2_archive(zf: zipfile.ZipFile) -> tuple[zipfile.ZipInfo, zipfile.ZipInfo | None]:
    """整包扫描并校验 ZIP 安全边界，返回主 .epru 条目与可选 project2.json 条目。"""
    infos = zf.infolist()
    if len(infos) > MAX_EPRO2_ENTRIES:
        raise Epro2FormatError(
            f".epro2 压缩包条目数过多（{len(infos)} > {MAX_EPRO2_ENTRIES}），已触发安全上限拦截。",
            code="EPRO2_TOO_LARGE",
        )

    _validate_raw_zip_names(zf, infos)
    total_uncompressed = 0
    epru_candidates: list[tuple[int, str, zipfile.ZipInfo]] = []
    project2_files: dict[str, zipfile.ZipInfo] = {}
    seen_names: set[str] = set()

    for info in infos:
        _validate_zip_entry_name(info.filename)
        if stat.S_ISLNK(info.external_attr >> 16):
            raise Epro2FormatError(".epro2 含符号链接条目。", code="EPRO2_ZIP_SLIP")
        norm_name = "/".join(p for p in info.filename.replace("\\", "/").split("/") if p not in ("", "."))
        low_name = norm_name.lower()
        if low_name in seen_names:
            raise Epro2FormatError(".epro2 含重复路径条目。")
        seen_names.add(low_name)
        if info.flag_bits & 0x1:
            raise Epro2FormatError(
                "该 .epro2 工程压缩包已设置密码加密，暂不支持直接解析；请在嘉立创EDA专业版中导出无密码的 .epro2 或 .eprj3 文件夹工程。",
                code="EPRO2_ENCRYPTED",
            )
        if info.is_dir():
            continue

        uncompressed = int(info.file_size or 0)
        compressed = int(info.compress_size or 0)
        if uncompressed > MAX_EPRO2_SINGLE_FILE_BYTES:
            limit_mb = MAX_EPRO2_SINGLE_FILE_BYTES // (1024 * 1024)
            raise Epro2FormatError(
                f".epro2 内部文件 {info.filename} 体积超过单文件安全上限（>{limit_mb} MB），已拒绝解包。",
                code="EPRO2_TOO_LARGE",
            )
        total_uncompressed += uncompressed
        if total_uncompressed > MAX_EPRO2_TOTAL_UNCOMPRESSED_BYTES:
            limit_mb = MAX_EPRO2_TOTAL_UNCOMPRESSED_BYTES // (1024 * 1024)
            raise Epro2FormatError(
                f".epro2 归档总解压体积超过安全上限（>{limit_mb} MB），已拒绝解包。",
                code="EPRO2_TOO_LARGE",
            )
        if uncompressed >= _RATIO_CHECK_MIN_UNCOMPRESSED_BYTES:
            if compressed <= 0 or (uncompressed / float(compressed)) > MAX_EPRO2_COMPRESSION_RATIO:
                raise Epro2FormatError(
                    f"检测到 .epro2 归档条目 {info.filename} 压缩比异常，已触发防解压炸弹拦截。",
                    code="EPRO2_TOO_LARGE",
                )

        if low_name.startswith("__macosx/"):
            continue
        if low_name.endswith(".epru"):
            depth = norm_name.count("/")
            epru_candidates.append((depth, low_name, info))
        elif low_name.rpartition("/")[2] == "project2.json":
            project2_files[low_name.rpartition("/")[0]] = info

    if not epru_candidates:
        raise Epro2FormatError(
            "该 .epro2 压缩包中未找到有效的 .epru 工程数据流，请确认其为嘉立创EDA专业版导出的工程归档文件。",
            code="EPRO2_MISSING_EPRU",
        )

    epru_candidates.sort(key=lambda item: (item[0], item[1]))
    _, name, epru_info = epru_candidates[0]
    parent = name.rpartition("/")[0]
    project2_info = project2_files.get(parent) or project2_files.get("")
    return epru_info, project2_info or next(iter(project2_files.values()), None)


def _sanitize_rel_name(raw: str, fallback: str) -> str:
    """清洗文档或目录名称，确保不越界且可用于跨平台文件系统。"""
    cleaned = _INVALID_FILENAME_RE.sub("_", str(raw or "").strip())
    cleaned = cleaned.strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:100]


def _alloc_unique_name(raw: str, fallback: str, used: set[str]) -> str:
    base = _sanitize_rel_name(raw, fallback)
    candidate = base
    suffix = 2
    while candidate.lower() in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate.lower())
    return candidate


def _parse_epru_line(line: str) -> tuple[dict[str, Any], Any] | None:
    if "||" not in line:
        return None
    outer_raw, inner_raw = line.split("||", 1)
    try:
        outer = _load_json(outer_raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(outer, dict) or "type" not in outer:
        return None
    inner_clean = inner_raw.strip()
    if inner_clean.endswith("|"):
        inner_clean = inner_clean[:-1].rstrip()
    if not inner_clean:
        if outer["type"] == "DOCHEAD":
            raise Epro2FormatError(".epru 文档头为空。")
        return outer, ""
    try:
        inner = _load_json(inner_clean)
    except json.JSONDecodeError as exc:
        if outer["type"] == "DOCHEAD":
            raise Epro2FormatError(".epru 文档头 JSON 损坏。") from exc
        return None
    if outer["type"] == "DOCHEAD" and (not isinstance(inner, dict) or not isinstance(inner.get("docType"), str)):
        raise Epro2FormatError(".epru 文档头缺少有效类型。")
    return outer, inner


def _is_hex_session_client(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 16 and all(c in "0123456789abcdefABCDEF" for c in value)


def _merge_repeated_dochead(doc: dict[str, Any], incoming: dict[str, Any]) -> bool:
    """折叠同一文档的递增日志头与合法正文尾段，拒绝有歧义的引用或正文。"""
    if doc["docType"] == "BLOB" and doc.get("uuid") == "BLOB" and incoming.get("uuid") == "BLOB":
        # 不同图元库与主工程各自携带独立的图片 BLOB 分段，合并保留全部 blob ID。
        doc["lines"].extend(incoming["lines"][1:])
        doc["records"].extend(incoming["records"][1:])
        return True

    old = doc["records"][0][0]
    new = incoming["records"][0][0]
    before, after = old.get("ticket"), new.get("ticket")
    if type(before) is not int or before < 0:
        return False

    def without_ticket(row):
        return {k: v for k, v in row.items() if k != "ticket"}

    def without_client(head):
        return {k: v for k, v in head.items() if k != "client"}

    if without_ticket(old) != without_ticket(new):
        return False
    # 嘉立创专业版部分导出会在成对递增元数据头后紧跟一条无 ticket 的正文头，
    # 该正文头可使用独立的 16 位十六进制子会话 client，但其余头字段必须一致。
    body_tail = "ticket" not in new and doc["docType"] in ("SYMBOL", "FOOTPRINT", "DEVICE", "SCH_PAGE", "PCB")
    if body_tail:
        if not doc.get("allow_body_tail"):
            return False
        same_client = incoming["head"].get("client") == doc["head"].get("client")
        if not (same_client or _is_hex_session_client(incoming["head"].get("client"))):
            return False
        if not (without_client(incoming["head"]).items() <= without_client(doc["head"]).items()):
            return False
    elif type(after) is not int or after <= before or doc["head"] != incoming["head"]:
        return False

    if body_tail:
        doc["allow_body_tail"] = False
        if len(incoming["lines"]) > 1:
            if not doc.get("meta") and incoming.get("meta"):
                doc["meta"] = incoming["meta"]
            existing_body = {
                (r[0].get("type"), r[0].get("id"))
                for r in doc["records"][1:]
                if isinstance(r[0], dict) and r[0].get("type") == "META"
            }
            for ln, rec in zip(incoming["lines"][1:], incoming["records"][1:]):
                if isinstance(rec[0], dict) and rec[0].get("type") == "META" and (rec[0].get("type"), rec[0].get("id")) in existing_body:
                    continue
                doc["lines"].append(ln)
                doc["records"].append(rec)
            # 若 incoming 含未解析的非 JSON 尾行，保持附加但不覆盖既有 META
            if len(incoming["lines"]) > len(incoming["records"]):
                doc["lines"].extend(incoming["lines"][len(incoming["records"]):])
        return True

    if len(doc["lines"]) > 1 and len(incoming["lines"]) > 1:
        # 两边都有正文时不能用更大的 ticket 掩盖不同的 META、图元或损坏行。
        if not (len(doc["lines"]) == len(doc["records"]) == len(incoming["lines"]) == len(incoming["records"])):
            return False
        for (a, x), (b, y) in zip(doc["records"][1:], incoming["records"][1:]):
            if x != y or without_ticket(a) != without_ticket(b):
                return False
    doc["allow_body_tail"] = True
    doc["lines"][0] = incoming["lines"][0]
    doc["records"][0] = incoming["records"][0]
    if len(incoming["lines"]) > 1:
        doc["lines"][1:] = incoming["lines"][1:]
        doc["records"][1:] = incoming["records"][1:]
        doc["meta"] = incoming["meta"]
    return True


def unpack_epru_text_to_eprj3_dir(
    epru_text: str,
    out_dir: Path,
    project_meta_override: dict[str, Any] | None = None,
    default_name: str = "Project",
) -> Path:
    """将 .epru 文本流无损展开为标准 .eprj3 目录结构，返回生成的主索引文件路径。"""
    docs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    for raw in epru_text.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        parsed_row = _parse_epru_line(stripped) if "||" in stripped else None
        if parsed_row is None:
            if cur is not None:
                cur["lines"].append(stripped)
            continue
        outer, inner = parsed_row
        if outer.get("type") == "DOCHEAD" and isinstance(inner, dict):
            cur = {
                "docType": inner.get("docType"),
                "uuid": inner.get("uuid"),
                "head": inner,
                "lines": [stripped],
                "meta": {},
                "records": [(outer, inner)],
            }
            docs.append(cur)
        elif cur is not None:
            cur["lines"].append(stripped)
            cur["records"].append((outer, inner))
            if outer.get("type") == "META" and isinstance(inner, dict):
                cur["meta"] = inner

    if not docs:
        raise Epro2FormatError(
            "未在 .epro2 / .epru 数据流中解析到任何有效 DOCHEAD 文档，文件可能已损坏或格式不受支持。",
            code="EPRO2_CORRUPTED",
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    project2 = project_meta_override if isinstance(project_meta_override, dict) else {}

    by_type_uuid: dict[tuple[str, str], dict[str, Any]] = {}
    by_type: dict[str, list[dict[str, Any]]] = {}
    for d in docs:
        dt = str(d.get("docType") or "")
        uid = str(d.get("uuid") or "")
        if dt and uid:
            if (dt, uid) in by_type_uuid:
                if _merge_repeated_dochead(by_type_uuid[(dt, uid)], d):
                    continue
                raise Epro2FormatError(f".epru 存在重复的 {dt} 文档 UUID，无法确定引用。")
            by_type_uuid[(dt, uid)] = d
        by_type.setdefault(dt, []).append(d)

    device_deps: dict[str, tuple[str | None, str | None]] = {}
    for dev in by_type.get("DEVICE", []):
        attrs = (dev.get("meta") or {}).get("attributes") or {}
        if isinstance(attrs, dict):
            sym_u = attrs.get("Symbol")
            fp_u = attrs.get("Footprint")
            device_deps[str(dev.get("uuid") or "")] = (
                str(sym_u) if sym_u else None,
                _footprint_uuid(fp_u) or None,
            )

    blob_doc = by_type.get("BLOB", [None])[0]
    blob_ids: set[str] = set()
    if blob_doc:
        for outer, _inner in blob_doc["records"]:
            if outer.get("type") == "BLOB":
                bid = str(outer.get("id") or "")
                if bid:
                    blob_ids.add(bid)

    def collect_doc_deps(doc: dict[str, Any]) -> tuple[list[str], list[str], list[str], bool]:
        sym_uuids: list[str] = []
        fp_uuids: list[str] = []
        dev_uuids: list[str] = []
        seen_sym: set[str] = set()
        seen_fp: set[str] = set()
        seen_dev: set[str] = set()
        needs_blob = False

        def add_sym(u: str | None) -> None:
            if u and u not in seen_sym and ("SYMBOL", u) in by_type_uuid:
                seen_sym.add(u)
                sym_uuids.append(u)

        def add_fp(u: str | None) -> None:
            if u and u not in seen_fp and ("FOOTPRINT", u) in by_type_uuid:
                seen_fp.add(u)
                fp_uuids.append(u)

        def add_dev(u: str | None) -> None:
            if u and u not in seen_dev and ("DEVICE", u) in by_type_uuid:
                seen_dev.add(u)
                dev_uuids.append(u)
                dsym, dfp = device_deps.get(u, (None, None))
                add_sym(dsym)
                add_fp(dfp)

        for outer, inner in doc["records"]:
            rtype = outer.get("type")
            if rtype == "ATTR" and isinstance(inner, dict):
                k = inner.get("key") or inner.get("name")
                v = inner.get("value", inner.get("val"))
                if k in ("Footprint", "FootprintName"):
                    add_fp(_footprint_uuid(v))
                elif isinstance(v, str) and v:
                    if k == "Device":
                        add_dev(v)
                    elif k == "Symbol":
                        add_sym(v)
            elif rtype == "COMPONENT" and isinstance(inner, dict):
                add_fp(_footprint_uuid(inner.get("footprintUuid")))
                add_fp(_footprint_uuid(inner.get("footprint")))
                attrs = inner.get("attrs")
                if isinstance(attrs, dict):
                    add_fp(_footprint_uuid(attrs.get("Footprint")))
                    add_fp(_footprint_uuid(attrs.get("FootprintName")))
                    for k, fn in (("Device", add_dev), ("Symbol", add_sym)):
                        val = attrs.get(k)
                        if isinstance(val, str) and val:
                            fn(val)
            elif rtype == "IMAGE" and isinstance(inner, dict):
                if blob_doc is not None:
                    needs_blob = True

        if blob_ids and not needs_blob:
            chunks = ["\n".join(doc["lines"])]
            for u in sym_uuids:
                chunks.append("\n".join(by_type_uuid[("SYMBOL", u)]["lines"]))
            for u in fp_uuids:
                chunks.append("\n".join(by_type_uuid[("FOOTPRINT", u)]["lines"]))
            joined = "\n".join(chunks)
            for bid in blob_ids:
                if bid and bid in joined:
                    needs_blob = True
                    break

        return sym_uuids, fp_uuids, dev_uuids, needs_blob

    # Shared library records get copied into every referencing page.
    remaining = MAX_EPRO2_TOTAL_UNCOMPRESSED_BYTES

    def write_doc(path: Path, lines: list[str]) -> None:
        nonlocal remaining
        data = ("\n".join(lines) + "\n").encode("utf-8")
        remaining -= len(data)
        if remaining < 0:
            raise Epro2FormatError(".epru 展开文档总大小超限。", code="EPRO2_TOO_LARGE")
        path.write_bytes(data)

    boards_profile: dict[str, Any] = {}
    for b in by_type.get("BOARD", []):
        uid = str(b.get("uuid") or "")
        if not uid:
            continue
        meta = b.get("meta") or {}
        boards_profile[uid] = {
            "uuid": uid,
            "title": meta.get("title") or "Board1",
            "zIndex": meta.get("zIndex", 1),
        }

    schematics_profile: dict[str, Any] = {}
    sch_dir_name_by_uuid: dict[str, str] = {}
    used_sch_dirs: set[str] = set()
    for idx, s in enumerate(by_type.get("SCH", []), start=1):
        uid = str(s.get("uuid") or f"sch_{idx}")
        meta = s.get("meta") or {}
        raw_title = str(meta.get("title") or f"Schematic{idx}")
        safe_title = _alloc_unique_name(raw_title, f"Schematic{idx}", used_sch_dirs)
        head = s.get("head") or {}
        sch_dir_name_by_uuid[uid] = safe_title
        schematics_profile[uid] = {
            "uuid": uid,
            "name": safe_title,
            "board": meta.get("board") or "",
            "source": meta.get("source") or "",
            "version": str(head.get("version") or ""),
            "updateTime": head.get("updateTime") or 0,
        }
        sch_dir = out_dir / "sch" / safe_title
        sch_dir.mkdir(parents=True, exist_ok=True)
        write_doc(sch_dir / f"{safe_title}.ecfg", s["lines"])

    sheets_profile: dict[str, Any] = {}
    used_pages_by_sch: dict[str, set[str]] = {}
    for idx, p in enumerate(by_type.get("SCH_PAGE", []), start=1):
        uid = str(p.get("uuid") or f"sheet_{idx}")
        meta = p.get("meta") or {}
        sch_uuid = str(meta.get("schematic") or "")
        sch_title = sch_dir_name_by_uuid.get(sch_uuid)
        if not sch_title:
            sch_title = _alloc_unique_name("Schematic1", "Schematic1", used_sch_dirs)
            if sch_uuid:
                sch_dir_name_by_uuid[sch_uuid] = sch_title
        used_pages = used_pages_by_sch.setdefault(sch_title, set())
        raw_page_title = str(meta.get("title") or uid or f"Sheet{idx}")
        safe_page_title = _alloc_unique_name(raw_page_title, f"Sheet{idx}", used_pages)
        head = p.get("head") or {}
        sheets_profile[uid] = {
            "uuid": uid,
            "title": safe_page_title,
            "schematic_uuid": sch_uuid,
            "zIndex": meta.get("zIndex", 1),
            "source": meta.get("source") or "",
            "version": str(head.get("version") or ""),
            "updateTime": head.get("updateTime") or 0,
        }

        sym_uuids, fp_uuids, dev_uuids, needs_blob = collect_doc_deps(p)
        out_lines: list[str] = []
        for u in sym_uuids:
            out_lines.extend(by_type_uuid[("SYMBOL", u)]["lines"])
        for u in fp_uuids:
            out_lines.extend(by_type_uuid[("FOOTPRINT", u)]["lines"])
        for u in dev_uuids:
            out_lines.extend(by_type_uuid[("DEVICE", u)]["lines"])
        if needs_blob and blob_doc:
            out_lines.extend(blob_doc["lines"])
        out_lines.extend(p["lines"])

        out_path = out_dir / "sch" / sch_title / f"{safe_page_title}.esch2"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        write_doc(out_path, out_lines)

    pcbs_profile: dict[str, Any] = {}
    pcb_dir = out_dir / "pcb"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    used_pcb_names: set[str] = set()
    for idx, pcb in enumerate(by_type.get("PCB", []), start=1):
        uid = str(pcb.get("uuid") or f"pcb_{idx}")
        meta = pcb.get("meta") or {}
        raw_title = str(meta.get("title") or uid or f"PCB{idx}")
        safe_title = _alloc_unique_name(raw_title, f"PCB{idx}", used_pcb_names)
        head = pcb.get("head") or {}
        pcbs_profile[uid] = {
            "uuid": uid,
            "title": safe_title,
            "board": meta.get("board") or "",
            "parent_uuid": meta.get("parent") or "",
            "source": meta.get("source") or "",
            "version": str(head.get("version") or ""),
            "updateTime": head.get("updateTime") or 0,
        }
        sym_uuids, fp_uuids, dev_uuids, _ = collect_doc_deps(pcb)
        out_lines = []
        for u in sym_uuids:
            out_lines.extend(by_type_uuid[("SYMBOL", u)]["lines"])
        for u in fp_uuids:
            out_lines.extend(by_type_uuid[("FOOTPRINT", u)]["lines"])
        for u in dev_uuids:
            out_lines.extend(by_type_uuid[("DEVICE", u)]["lines"])
        out_lines.extend(pcb["lines"])

        out_path = pcb_dir / f"{safe_title}.epcb2"
        write_doc(out_path, out_lines)

    panels_profile: dict[str, Any] = {}
    panel_dir = out_dir / "panel"
    panel_dir.mkdir(parents=True, exist_ok=True)
    used_panel_names: set[str] = set()
    for idx, pan in enumerate(by_type.get("PANEL", []), start=1):
        uid = str(pan.get("uuid") or f"panel_{idx}")
        meta = pan.get("meta") or {}
        raw_title = str(meta.get("title") or f"Panel{idx}")
        safe_title = _alloc_unique_name(raw_title, f"Panel{idx}", used_panel_names)
        panels_profile[uid] = {
            "uuid": uid,
            "title": safe_title,
            "zIndex": meta.get("zIndex"),
        }
        out_path = panel_dir / f"{safe_title}.epan2"
        write_doc(out_path, pan["lines"])

    cfg_doc = by_type.get("CONFIG", [None])[0]
    universal_cfg: dict[str, Any] = {}
    default_sheet = ""
    owner_uuid = ""
    if cfg_doc:
        head_obj = cfg_doc.get("head")
        user_obj = head_obj.get("user") if isinstance(head_obj, dict) else None
        owner_uuid = str((user_obj.get("uuid") if isinstance(user_obj, dict) else "") or "")
        for outer, inner in cfg_doc["records"]:
            if outer.get("type") == "UNIVERSAL" and isinstance(inner, dict):
                universal_cfg = inner
            elif outer.get("type") == "META" and isinstance(inner, dict):
                default_sheet = str(inner.get("defaultSheet") or "")

    proj_title = str(project2.get("title") or default_name or "Project").strip() or "Project"
    safe_idx_stem = _sanitize_rel_name(proj_title, "Project")
    eprj3_obj = {
        "name": proj_title,
        "owner_uuid": owner_uuid,
        "creator_uuid": owner_uuid,
        "content": project2.get("introduction") or "",
        "archive": False,
        "cbb_project": bool(project2.get("cbb_project", False)),
        "thumb": "",
        "ticket": 1,
        "g_ticket": 1,
        "boards": [],
        "block_symbol_attrs_groups": {},
        "default_sheet": default_sheet,
        "branch_uuid": "",
        "pcb_count": len(pcbs_profile),
        "format": "folder",
        "profile": {
            "boards": boards_profile,
            "schematics": schematics_profile,
            "sheets": sheets_profile,
            "pcbs": pcbs_profile,
            "panels": panels_profile,
            "blockSymbols": {},
            "owner": {"uuid": owner_uuid},
            "simSchematics": {},
            "simulations": {},
        },
        "config": {
            "defaultSheet": default_sheet,
            "settings": {
                "UNIVERSAL": {
                    "dataType": "UNIVERSAL",
                    "data": universal_cfg,
                }
            },
        },
    }
    eprj3_path = out_dir / f"{safe_idx_stem}.eprj3"
    eprj3_path.write_text(
        json.dumps(eprj3_obj, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return eprj3_path


@contextlib.contextmanager
def open_epro2_as_eprj3_dir(archive_path: str | Path) -> Iterator[Path]:
    """在系统临时目录安全展开 .epro2 / .epru 工程并托管自动清理。"""
    target = Path(archive_path)
    raise_if_legacy_project_path(target)
    if not target.is_file():
        raise FileNotFoundError(f"工程文件不存在: {target}")

    try:
        file_size = target.stat().st_size
    except OSError as exc:
        raise Epro2FormatError(f"无法读取工程文件大小（{target.name}）：{exc}", code="EPRO2_CORRUPTED") from exc

    if file_size > MAX_EPRO2_ARCHIVE_BYTES:
        limit_mb = MAX_EPRO2_ARCHIVE_BYTES // (1024 * 1024)
        raise Epro2FormatError(
            f"工程文件 {target.name} 体积超过安全上限（>{limit_mb} MB），已中止读取。",
            code="EPRO2_TOO_LARGE",
        )

    suffix = target.suffix.lower()
    project2_meta: dict[str, Any] = {}

    if suffix == ".epru":
        try:
            epru_text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise Epro2FormatError(
                f"工程数据流 {target.name} 不是有效的 UTF-8 编码文本：{exc}",
                code="EPRO2_INVALID_ENCODING",
            ) from exc
        except OSError as exc:
            raise Epro2FormatError(
                f"读取 .epru 工程数据流失败（{target.name}）：{exc}",
                code="EPRO2_CORRUPTED",
            ) from exc
    else:
        try:
            with zipfile.ZipFile(target, "r") as zf:
                epru_info, project2_info = _validate_epro2_archive(zf)
                epru_bytes = _read_zip_member_bounded(zf, epru_info, MAX_EPRO2_SINGLE_FILE_BYTES)
                try:
                    epru_text = epru_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise Epro2FormatError(
                        f".epro2 内部文件 {epru_info.filename} 编码损坏，无法按 UTF-8 解析。",
                        code="EPRO2_INVALID_ENCODING",
                    ) from exc

                if project2_info is not None:
                    p2_bytes = _read_zip_member_bounded(zf, project2_info, 4 * 1024 * 1024)
                    try:
                        raw_p2 = _load_json(p2_bytes.decode("utf-8"))
                        if isinstance(raw_p2, dict):
                            project2_meta = raw_p2
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise Epro2FormatError(
                            f".epro2 内部元数据 project2.json 解析失败：{exc}",
                            code="EPRO2_CORRUPTED",
                        ) from exc
        except Epro2FormatError:
            raise
        except (zipfile.BadZipFile, EOFError, OSError, zlib.error, NotImplementedError,
                ValueError, struct.error, OverflowError) as exc:
            raise Epro2FormatError(
                f"文件 {target.name} 不是有效的 .epro2 压缩包或已损坏：{exc}",
                code="EPRO2_CORRUPTED",
            ) from exc

    with tempfile.TemporaryDirectory(prefix="pinbridge_epro2_") as tmp_dir:
        out_root = Path(tmp_dir) / "project"
        unpack_epru_text_to_eprj3_dir(
            epru_text=epru_text,
            out_dir=out_root,
            project_meta_override=project2_meta,
            default_name=target.stem,
        )
        yield out_root
