"""工作台本机缓存与模型配置持久化（默认位于 ~/.pinbridge-eda，支持 PINBRIDGE_HOME 隔离）。"""

from __future__ import annotations

import json
import os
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


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


MAX_RECENT_PROJECTS = 2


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
    configured = raw.get("configured")
    if not isinstance(configured, list):
        configured = []
    active = raw.get("active") if isinstance(raw.get("active"), dict) else None
    return {"active": active, "configured": configured}


def save_models_store(store: dict[str, Any]) -> dict[str, Any]:
    """保存本机模型配置到用户目录。"""
    clean = {
        "active": store.get("active"),
        "configured": list(store.get("configured") or []),
    }
    _write_json(get_data_dir() / "web_models.json", clean)
    return clean


def to_public_models_view(store: dict[str, Any]) -> dict[str, Any]:
    """剥离真实 api_key，仅向前端返回脱敏信息与状态标志。"""
    public_list: list[dict[str, Any]] = []
    for item in store.get("configured") or []:
        if not isinstance(item, dict):
            continue
        raw_key = str(item.get("api_key") or "")
        public_list.append(
            {
                "id": item.get("id"),
                "kind": item.get("kind", "preset"),
                "preset": item.get("preset", ""),
                "name": item.get("name", ""),
                "base_url": item.get("base_url", ""),
                "protocol": item.get("protocol", "openai"),
                "retry": item.get("retry", "default"),
                "models": list(item.get("models") or []),
                "has_key": bool(raw_key),
                "key_masked": mask_api_key(raw_key),
                "is_subscription": bool(raw_key.startswith("sk-sp-")),
            }
        )
    return {
        "active": store.get("active"),
        "configured": public_list,
    }
