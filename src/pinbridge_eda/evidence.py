"""Project evidence and bounded archive handling shared by reports and gates."""
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import tempfile
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import epro2_loader as loader
from .eprj3_parser import _resolve_project_root

CORE_PROJECT_SUFFIXES = (".eprj3", ".esch2", ".epcb2", ".epan2")
_ARCHIVES = {".epro2", ".epru", ".zip"}
_MAX_PLAIN_ZIP_ENTRIES = 512
_MAX_PLAIN_ZIP_BYTES = loader.MAX_EPRO2_ARCHIVE_BYTES


@contextmanager
def _workspace():
    # Python 3.13+ creates Windows temp dirs with a private ACL which can
    # exclude the restricted process itself. Inherit the temp parent's ACL.
    if os.name != "nt":
        with tempfile.TemporaryDirectory() as directory:
            yield Path(directory)
        return
    stage = Path(tempfile.gettempdir()) / ("evidence_" + uuid4().hex)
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
        raise loader.Epro2FormatError("工程包超过大小限制", code="EPRO2_TOO_LARGE")
    suffix = path.suffix.lower()
    meta: dict[str, Any] = {}
    if suffix == ".epru":
        try:
            stream = path.read_text("utf-8")
        except UnicodeDecodeError as exc:
            raise loader.Epro2FormatError("工程数据流编码无效", code="EPRO2_INVALID_ENCODING") from exc
        except OSError as exc:
            raise ValueError("工程数据流编码或读取失败") from exc
        with _workspace() as stage:
            root = stage / "project"
            loader.unpack_epru_text_to_eprj3_dir(stream, root, project_meta_override=meta,
                                                 default_name=path.stem)
            yield root
        return

    try:
        archive = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, EOFError, OSError, zlib.error, NotImplementedError,
            ValueError, struct.error, OverflowError) as exc:
        raise loader.Epro2FormatError("工程压缩包损坏或格式无效", code="EPRO2_CORRUPTED") from exc
    with archive:
        try:
            data, info = loader._validate_epro2_archive(archive)
        except loader.Epro2FormatError as exc:
            if suffix == ".zip" and exc.code == "EPRO2_MISSING_EPRU":
                with _workspace() as stage:
                    yield _extract_eprj3_zip(archive, stage)
                return
            raise
        raw = loader._read_zip_member_bounded(archive, data, loader.MAX_EPRO2_SINGLE_FILE_BYTES)
        try:
            stream = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise loader.Epro2FormatError("工程数据流编码无效", code="EPRO2_INVALID_ENCODING") from exc
        if info:
            raw_meta = loader._read_zip_member_bounded(archive, info, 4 * 1024 * 1024)
            try:
                value = loader._load_json(raw_meta.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise loader.Epro2FormatError("工程元数据损坏") from exc
            if isinstance(value, dict):
                meta = value
    with _workspace() as stage:
        root = stage / "project"
        loader.unpack_epru_text_to_eprj3_dir(stream, root, project_meta_override=meta,
                                             default_name=path.stem)
        yield root


@contextmanager
def _open_project_root(project_path_or_root):
    target = Path(project_path_or_root)
    loader.raise_if_legacy_project_path(target)
    if not target.exists():
        raise FileNotFoundError("工程不存在")
    if target.is_dir():
        yield _resolve_project_root(target)[0]
    elif target.suffix.lower() == ".eprj3":
        yield target.parent
    elif target.suffix.lower() in _ARCHIVES:
        with _project(target) as root:
            yield root
    else:
        raise ValueError("不支持的工程文件格式")


def compute_root_fingerprint(root: Path) -> dict:
    entries = []
    resolved_root = root.resolve()
    for path in root.rglob("*"):
        if path.suffix.lower() not in CORE_PROJECT_SUFFIXES or not path.is_file():
            continue
        if not path.resolve().is_relative_to(resolved_root):
            raise ValueError("工程核心文件指向工程外")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                digest.update(chunk)
        entries.append((path.relative_to(root).as_posix(), digest.hexdigest()))
    entries.sort()
    raw = json.dumps(entries, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return dict(algorithm="sha256", project_digest=hashlib.sha256(raw.encode()).hexdigest(),
                file_count=len(entries), files=[dict(rel_path=p, sha256=h) for p, h in entries])


def compute_project_fingerprint(project_path_or_root) -> dict:
    with _open_project_root(project_path_or_root) as root:
        return compute_root_fingerprint(root)


def _hex(value):
    return isinstance(value, str) and re.fullmatch("[a-fA-F0-9]{64}", value) is not None


def compact_fingerprint(fp: dict | None) -> dict | None:
    if not isinstance(fp, dict) or not _hex(fp.get("project_digest")):
        return None
    out = dict(algorithm="sha256", project_digest=fp["project_digest"].lower())
    if "file_count" in fp:
        count = fp["file_count"]
        out["file_count"] = count if type(count) is int else -1
    elif isinstance(fp.get("files"), list):
        out["file_count"] = len(fp["files"])
    return out


def _file_map(files):
    result = {}
    if not isinstance(files, list):
        return None
    for item in files:
        if not isinstance(item, dict) or not _hex(item.get("sha256")):
            return None
        path = item.get("rel_path")
        if not isinstance(path, str):
            return None
        path = path.replace(chr(92), "/")
        if (any(part in ("", ".", "..") for part in path.split("/"))
                or re.search(r"(?i):|appdata|pinbridge[_]epro2[_]|pb[-][a-f0-9]{32}|[\x00-\x1f]", path)
                or path in result):
            return None
        result[path] = item["sha256"].lower()
    return result


def extract_evidence_fingerprint(payload_or_path) -> dict | None:
    data = payload_or_path
    error = "报告文件必须为有效的 JSON 对象"
    if isinstance(data, (str, Path)):
        try:
            data = json.loads(Path(data).read_text("utf-8-sig"))
        except FileNotFoundError:
            raise FileNotFoundError("报告文件不存在") from None
        except (ValueError, RecursionError):
            raise ValueError(error) from None
    if not isinstance(data, dict):
        raise ValueError(error)
    sources = [data, *(data.get(k) for k in ("repair_brief", "analysis", "compact"))]
    candidates = [s.get("evidence_fingerprint") for s in sources if isinstance(s, dict)]
    pf = data.get("project_fingerprint")
    if _hex(pf):
        candidates.append(dict(project_digest=pf))
    elif isinstance(pf, dict):
        candidates.append(pf)
    result = {}
    mapping = None
    for raw in candidates:
        fp = compact_fingerprint(raw)
        if not fp:
            continue
        if any(k in result and result[k] != v for k, v in fp.items()):
            result["conflict"] = True
        for key, value in fp.items():
            result.setdefault(key, value)
        if "files" in raw:
            current = _file_map(raw["files"])
            if current is None or (mapping is not None and current != mapping):
                result["conflict"] = True
            elif mapping is None:
                mapping = current
                result["files"] = [dict(rel_path=p, sha256=h) for p, h in mapping.items()]
    return result or None


def verify_evidence_binding(project_path, report_or_snapshot) -> dict:
    expected = extract_evidence_fingerprint(report_or_snapshot) or {}
    actual = compute_project_fingerprint(project_path)
    old, new = expected.get("project_digest", ""), actual["project_digest"]
    before, after = {}, {}
    valid_manifest = True
    if "files" in expected:
        before = _file_map(expected["files"])
        actual_files = _file_map(actual["files"])
        valid_manifest = actual_files is not None
        after = actual_files or {}
    changed = sorted(p for p in before.keys() & after.keys() if before[p] != after[p])
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    ok = (valid_manifest and old == new and not expected.get("conflict") and before == after
          and expected.get("file_count", actual["file_count"]) == actual["file_count"])
    status = "MATCH" if ok else "STALE_EVIDENCE" if old else "MISSING_FINGERPRINT"
    message = f"{status} 预期 {old[:12] or '缺失'}，实际 {new[:12]}"
    message += f"，修改 {len(changed)}，新增 {len(added)}，删除 {len(removed)}"
    if "files" not in expected:
        message += "（无逐文件清单，无法定位差异）"
    return dict(ok=ok, status=status, expected_digest=old, actual_digest=new,
                changed_files=changed, added_files=added, removed_files=removed, message_zh=message)
