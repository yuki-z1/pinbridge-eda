"""工作台本机缓存与模型配置持久化（默认位于 ~/.pinbridge-eda，支持 PINBRIDGE_HOME 隔离）。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def get_data_dir() -> Path:
    """获取本机工作台缓存目录，优先读取 PINBRIDGE_HOME 环境变量。"""
    custom = os.environ.get("PINBRIDGE_HOME", "").strip()
    base = Path(custom) if custom else (Path.home() / ".pinbridge-eda")
    base.mkdir(parents=True, exist_ok=True)
    return base


def mask_api_key(key: str) -> str:
    """将 API Key 脱敏为前后各留少量字符的掩码字符串，绝不明文回传前端。"""
    clean = (key or "").strip()
    if not clean:
        return ""
    if "••••" in clean:
        return clean
    if len(clean) <= 10:
        return "•" * len(clean)
    return f"{clean[:6]}••••••••{clean[-4:]}"


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


_RECENT_LOCK = threading.RLock()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as stream:
            tmp = stream.name
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                tmp = None
                return
            except PermissionError:
                if attempt >= 4:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


MAX_RECENT_PROJECTS = 2


def _dedupe_models(models: Any) -> list[str]:
    """去除空白项并保序去重模型 ID 列表。"""
    if not isinstance(models, (list, tuple)):
        return []
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in models:
        val = str(item or "").strip()
        if not val or val in seen:
            continue
        seen.add(val)
        cleaned.append(val)
    return cleaned


def _normalize_model_record(item: dict[str, Any]) -> dict[str, Any]:
    """规范化单条模型配置，确保 models 去重且 default_model 有效。"""
    rec = dict(item)
    models = _dedupe_models(rec.get("models") or [])
    default_model = str(rec.get("default_model") or "").strip()
    if default_model and models and default_model not in models:
        models.append(default_model)
    elif not default_model and models:
        default_model = models[0]
    rec["models"] = models
    if default_model:
        rec["default_model"] = default_model
    else:
        rec.pop("default_model", None)
    return rec


def load_recent_projects() -> list[dict[str, Any]]:
    """读取最近打开工程列表（最多 2 条，按最近时间倒序）。"""
    path = get_data_dir() / "recent_projects.json"
    data = _read_json(path, [])
    if not isinstance(data, list):
        return []
    valid: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, dict) and item.get("path"):
            valid.append(item)
    return valid[:MAX_RECENT_PROJECTS]


def record_recent_project(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """写入最近工程缓存，按规范化路径去重并保持最多 2 条。"""
    with _RECENT_LOCK:
        return _record_recent_project(entry)


def _record_recent_project(entry: dict[str, Any]) -> list[dict[str, Any]]:
    target_path = str(entry.get("path") or "").strip()
    if not target_path:
        return load_recent_projects()
    norm_key = os.path.normcase(os.path.normpath(target_path))
    items = load_recent_projects()
    filtered = [
        it for it in items if os.path.normcase(os.path.normpath(str(it.get("path") or ""))) != norm_key
    ]
    new_entry = {
        "name": str(entry.get("name") or Path(target_path).name),
        "path": target_path,
        "mcu": str(entry.get("mcu") or ""),
        "components": int(entry.get("components") or 0),
        "nets": int(entry.get("nets") or 0),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    updated = [new_entry, *filtered][:MAX_RECENT_PROJECTS]
    _write_json(get_data_dir() / "recent_projects.json", updated)
    return updated


def load_models_store() -> dict[str, Any]:
    """读取本机模型配置（默认为空，绝不预设虚假可用密钥）。"""
    path = get_data_dir() / "web_models.json"
    raw = _read_json(path, {"active": None, "configured": []})
    if not isinstance(raw, dict):
        return {"active": None, "configured": []}
    raw_configured = raw.get("configured")
    if not isinstance(raw_configured, list):
        raw_configured = []
    configured = [
        _normalize_model_record(item)
        for item in raw_configured
        if isinstance(item, dict)
    ]
    active = raw.get("active") if isinstance(raw.get("active"), dict) else None
    return {"active": active, "configured": configured}


def save_models_store(store: dict[str, Any]) -> dict[str, Any]:
    """保存本机模型配置到用户目录。"""
    normalized_cfg = [
        _normalize_model_record(item)
        for item in (store.get("configured") or [])
        if isinstance(item, dict)
    ]
    clean = {
        "active": store.get("active"),
        "configured": normalized_cfg,
    }
    _write_json(get_data_dir() / "web_models.json", clean)
    return clean


def to_public_models_view(store: dict[str, Any]) -> dict[str, Any]:
    """剥离真实 api_key，仅向前端返回脱敏信息与状态标志。"""
    public_list: list[dict[str, Any]] = []
    for raw_item in store.get("configured") or []:
        if not isinstance(raw_item, dict):
            continue
        item = _normalize_model_record(raw_item)
        raw_key = str(item.get("api_key") or "")
        models = list(item.get("models") or [])
        default_model = str(item.get("default_model") or (models[0] if models else ""))
        public_list.append(
            {
                "id": item.get("id"),
                "kind": item.get("kind", "preset"),
                "preset": item.get("preset", ""),
                "name": item.get("name", ""),
                "base_url": item.get("base_url", ""),
                "protocol": item.get("protocol", "openai"),
                "retry": item.get("retry", "default"),
                "models": models,
                "default_model": default_model,
                "has_key": bool(raw_key),
                "key_masked": mask_api_key(raw_key),
                "is_subscription": bool(raw_key.startswith("sk-sp-")),
            }
        )
    return {
        "active": store.get("active"),
        "configured": public_list,
    }


_PIN_OVERRIDES_LOCK = threading.RLock()


def _load_all_pin_overrides() -> dict[str, Any]:
    path = get_data_dir() / "pin_overrides.json"
    raw = _read_json(path, {})
    return raw if isinstance(raw, dict) else {}


def load_pin_overrides(project_key: str) -> dict[str, Any] | None:
    """读取指定工程保存的工程外引脚人工修正记录。"""
    key = str(project_key or "").strip()
    if not key:
        return None
    with _PIN_OVERRIDES_LOCK:
        data = _load_all_pin_overrides()
        rec = data.get(key)
        return dict(rec) if isinstance(rec, dict) else None


def save_pin_overrides(project_key: str, record: dict[str, Any]) -> dict[str, Any]:
    """线程安全原子写入工程外引脚人工修正记录（绝不写入用户工程目录）。"""
    key = str(project_key or "").strip()
    if not key:
        raise ValueError("工程键为空，无法保存引脚修正记录")
    with _PIN_OVERRIDES_LOCK:
        data = _load_all_pin_overrides()
        data[key] = dict(record)
        _write_json(get_data_dir() / "pin_overrides.json", data)
        return dict(record)


def clear_pin_overrides(project_key: str) -> None:
    """清除指定工程保存的人工修正记录，恢复自动识别。"""
    key = str(project_key or "").strip()
    if not key:
        return
    with _PIN_OVERRIDES_LOCK:
        data = _load_all_pin_overrides()
        if key in data:
            del data[key]
            _write_json(get_data_dir() / "pin_overrides.json", data)
