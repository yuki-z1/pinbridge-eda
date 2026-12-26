"""模型配置的公开视图、发现、校验和持久化。"""

from __future__ import annotations

import re
import threading
import time
import urllib.parse
from typing import Any

from pinbridge_eda.llm_client import (
    MULTIMODAL_NOT_EXECUTED_NOTICE_ZH,
    NON_MULTIMODAL_NOTICE_ZH,
    resolve_model_vision_capability,
    LlmClientError,
    PROVIDER_PRESETS,
    SUBSCRIPTION_ENDPOINTS,
    _invalid_header_key,
    _redact_url_credentials,
    _sanitize_secret,
    _valid_http_url,
    check_subscription_endpoint_mismatch,
    dedupe_model_ids,
    discover_models,
    make_openai_client,
)
from pinbridge_eda.web.storage import load_models_store, save_models_store, to_public_models_view

from ._facade_deps import default_repo_root, resolve_service_attr, service_function


def _preset_templates() -> list[dict[str, Any]]:
    templates: list[dict[str, Any]] = []
    for pid, meta in PROVIDER_PRESETS.items():
        sub = SUBSCRIPTION_ENDPOINTS.get(pid)
        templates.append(
            {
                "id": pid,
                "name": meta.get("vendor") or pid,
                "base_url": meta.get("base_url") or "",
                "env_key": meta.get("env_key") or "",
                "default_model": meta.get("default_model") or "",
                "tier": meta.get("tier") or "economy",
                "supports_vision": meta.get("supports_vision", "unknown"),
                "subscription_endpoints": sub,
            }
        )
    return templates


def _configured_vision(store: dict[str, Any]) -> dict[str, Any]:
    active = store.get("active") or {}
    preset = next((c.get("preset") for c in store.get("configured") or []
                   if active.get("id") and c.get("id") == active["id"]), None)
    return service_function(resolve_model_vision_capability)(preset, active.get("model"))


def _public_models(store: dict[str, Any]) -> dict[str, Any]:
    pub = service_function(to_public_models_view)(store)
    vision = resolve_service_attr("_active_vision", _configured_vision)(pub)
    pub.update(active_vision=vision, non_multimodal_notice_zh=NON_MULTIMODAL_NOTICE_ZH,
               multimodal_not_executed_notice_zh=MULTIMODAL_NOT_EXECUTED_NOTICE_ZH)
    if pub["active"]:
        pub["active"] = dict(pub["active"], supports_vision=vision["supports_vision"],
                             multimodal_notice_zh=MULTIMODAL_NOT_EXECUTED_NOTICE_ZH,
                             vision_status=vision["vision_status"], notice_zh=NON_MULTIMODAL_NOTICE_ZH)
    capability_for = service_function(resolve_model_vision_capability)
    for item in pub["configured"]:
        item["base_url"] = _redact_url_credentials(item["base_url"])
        preset = item["preset"]
        capability = capability_for(preset, item["default_model"])
        item.update(supports_vision=capability["supports_vision"], vision_status=capability["vision_status"],
                    model_vision_map={m: capability_for(preset, m)["supports_vision"]
                                      for m in item["models"]})
    return pub


def get_models_state() -> dict[str, Any]:
    """获取本机已配置模型（密钥已脱敏）、订阅端点参考与程序所在绝对路径。"""
    store = resolve_service_attr("load_models_store", load_models_store)()
    pub = service_function(_public_models)(store)
    return {
        "ok": True,
        **pub,
        "app_dir": str(resolve_service_attr("_repo_root", default_repo_root)().resolve()),
        "presets": service_function(_preset_templates)(),
        "subscription_endpoints": SUBSCRIPTION_ENDPOINTS,
    }


def _restore_model_url(url: str, existing: dict[str, Any] | None) -> str:
    """编辑时只为完全匹配的脱敏地址恢复原值，避免把占位符写回配置。"""
    if "[REDACTED]" not in url:
        return url
    saved = str((existing or {}).get("base_url") or "")
    if url != _redact_url_credentials(saved):
        raise ValueError("API 地址已变更，请重新输入完整的 API 地址")
    return saved


def _saved_model_key(existing: dict[str, Any] | None, base_url: str) -> str:
    if not existing or not existing.get("api_key"):
        return ""

    def origin(url: str) -> tuple[str, str]:
        parsed = urllib.parse.urlsplit(url.strip())
        return parsed.scheme.lower(), parsed.netloc.lower()

    if base_url and origin(base_url) != origin(str(existing.get("base_url") or "")):
        raise ValueError("API 地址已变更，请重新输入对应的 API 密钥")
    return str(existing["api_key"])


def discover_models_for_web(payload: dict[str, Any]) -> dict[str, Any]:
    """代理检测可用模型列表；编辑已保存配置未重输密钥时自动复用本机已存密钥，绝不回传明文 Key。"""
    store = resolve_service_attr("load_models_store", load_models_store)()
    configured: list[dict[str, Any]] = list(store.get("configured") or [])
    edit_id = str(payload.get("id") or "").strip()
    kind = str(payload.get("kind") or "preset").strip()
    preset_id = str(payload.get("preset") or payload.get("provider") or "").strip()
    raw_key = str(payload.get("api_key") or "").strip()
    raw_base_url = str(payload.get("base_url") or "").strip()
    raw_proto = str(payload.get("protocol") or "").strip()

    existing = None
    if edit_id:
        existing = next((m for m in configured if m.get("id") == edit_id), None)
    if existing is None and kind == "preset" and preset_id:
        existing = next((m for m in configured if m.get("kind") == "preset" and m.get("preset") == preset_id), None)

    effective_pid = preset_id or (str(existing.get("preset") or "") if existing and existing.get("kind") == "preset" else "")
    preset_base = str((PROVIDER_PRESETS.get(effective_pid) or {}).get("base_url") or "").strip()
    resolved_base_url = raw_base_url or (str(existing.get("base_url") or "").strip() if existing else "") or preset_base
    resolved_base_url = _restore_model_url(resolved_base_url, existing)

    resolved_key = raw_key
    if not raw_key or "••••" in raw_key:
        resolved_key = service_function(_saved_model_key)(existing, resolved_base_url)

    if raw_proto and raw_proto != "auto":
        resolved_proto: str | None = raw_proto
    elif existing and existing.get("protocol") not in {None, "", "auto"}:
        resolved_proto = str(existing.get("protocol"))
    else:
        resolved_proto = None

    res = service_function(discover_models)(
        resolved_base_url,
        resolved_key,
        provider_id=effective_pid or None,
        protocol=resolved_proto,
    )
    # 二次剥离安全兜底：绝不向前端返回任何密钥字段
    res.pop("api_key", None)
    for field in ("error", "message"):
        if isinstance(res.get(field), str):
            res[field] = _sanitize_secret(res[field], resolved_key)
    return res


_MODELS_LOCK = threading.RLock()


def mutate_models(payload: dict[str, Any]) -> dict[str, Any]:
    """保存、切换或删除本机模型配置，含 sk-sp- 与按量地址错配硬阻断。"""
    action = str(payload.get("action") or "save")
    if action in {"test", "check_mismatch"}:
        return service_function(_apply_model_action)(payload, action)
    with _MODELS_LOCK:
        return service_function(_apply_model_action)(payload, action)


def _apply_model_action(payload: dict[str, Any], action: str) -> dict[str, Any]:
    store = resolve_service_attr("load_models_store", load_models_store)()
    configured: list[dict[str, Any]] = list(store.get("configured") or [])
    active = store.get("active")

    if action == "check_mismatch":
        res = service_function(check_subscription_endpoint_mismatch)(
            str(payload.get("api_key") or ""),
            str(payload.get("base_url") or ""),
            provider_id=payload.get("provider_id") or None,
            protocol=payload.get("protocol") or None,
        )
        return {"ok": True, **res}

    if action == "test":
        target_id = str(payload.get("id") or "").strip()
        if target_id:
            found = next((m for m in configured if m.get("id") == target_id), None)
            if not found:
                raise ValueError("未找到指定的模型配置")
            provider_id = str(found.get("preset") or "custom")
            api_key = str(found.get("api_key") or "")
            base_url = str(found.get("base_url") or "")
            protocol = None if found.get("protocol") in {None, "", "auto"} else str(found.get("protocol"))
            models_list = service_function(dedupe_model_ids)(found.get("models") or [])
            default_choice = str(found.get("default_model") or (models_list[0] if models_list else ""))
            model_name = str(payload.get("model") or default_choice or found.get("name") or "")
        else:
            provider_id = str(payload.get("preset") or payload.get("custom_id") or "custom").strip()
            api_key = str(payload.get("api_key") or "").strip()
            base_url = str(payload.get("base_url") or "").strip()
            raw_proto = str(payload.get("protocol") or "").strip()
            protocol = None if raw_proto in {"", "auto"} else raw_proto
            models_in = [str(m).strip() for m in (payload.get("models") or []) if str(m).strip()]
            model_name = str(payload.get("model") or (models_in[0] if models_in else "")).strip()

        t0 = time.monotonic()
        try:
            preset_url = (PROVIDER_PRESETS.get(provider_id) or {}).get("base_url", "")
            if not _valid_http_url(base_url or preset_url):
                raise LlmClientError("API 地址格式无效，需以 http:// 或 https:// 开头")
            if _invalid_header_key(api_key):
                raise LlmClientError("API 密钥包含非法请求头字符")
            if not api_key and base_url and base_url != preset_url:
                raise LlmClientError("测试自定义 API 地址时请提供对应的 API 密钥")
            client_fn = resolve_service_attr("make_openai_client", make_openai_client)(
                provider_id=provider_id,
                api_key=api_key or None,
                model=model_name or None,
                base_url=base_url or None,
                protocol=protocol,
            )
            resp = client_fn([{"role": "user", "content": "请仅回复OK"}])
            latency_ms = int(resp.get("latency_ms") or round((time.monotonic() - t0) * 1000))
            reply_text = _sanitize_secret(str(resp.get("content") or "").strip(), api_key)
            model = _sanitize_secret(str(resp.get("model") or model_name), api_key)
            if not reply_text:
                return {
                    "ok": False,
                    "latency_ms": latency_ms,
                    "model": model,
                    "error": "模型返回内容为空",
                    "message": "连接测试失败：模型返回内容为空",
                }
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "model": model,
                "reply_preview": reply_text[:60],
                "message": f"连接成功（{latency_ms} ms）",
            }
        except (LlmClientError, ValueError, OSError) as exc:
            message = _sanitize_secret(str(exc), api_key)
            return {
                "ok": False,
                "latency_ms": int(round((time.monotonic() - t0) * 1000)),
                "error": message,
                "message": f"连接测试失败：{message}",
            }

    if action == "set_active":
        target_id = str(payload.get("id") or "")
        found = next((m for m in configured if m.get("id") == target_id), None)
        if not found:
            raise ValueError("未找到指定的模型配置")
        models = service_function(dedupe_model_ids)(found.get("models") or [])
        default_choice = str(found.get("default_model") or (models[0] if models else ""))
        chosen_model = str(payload.get("model") or default_choice or found.get("name") or target_id).strip()
        if chosen_model and chosen_model not in models:
            models = service_function(dedupe_model_ids)([*models, chosen_model])
        found["models"] = models
        if chosen_model:
            found["default_model"] = chosen_model
        store["configured"] = configured
        store["active"] = {"id": target_id, "name": found.get("name"), "model": chosen_model}
        service_function(save_models_store)(store)
        return service_function(get_models_state)()

    if action == "delete":
        target_id = str(payload.get("id") or "")
        configured = [m for m in configured if m.get("id") != target_id]
        store["configured"] = configured
        if isinstance(active, dict) and active.get("id") == target_id:
            if configured:
                first = configured[0]
                f_models = first.get("models") or []
                store["active"] = {
                    "id": first.get("id"),
                    "name": first.get("name"),
                    "model": f_models[0] if f_models else first.get("name"),
                }
            else:
                store["active"] = None
        service_function(save_models_store)(store)
        return service_function(get_models_state)()

    if action == "save":
        kind = str(payload.get("kind") or "preset")
        edit_id = str(payload.get("id") or "").strip()
        raw_key = str(payload.get("api_key") or "").strip()
        preset_id = str(payload.get("preset") or "").strip()

        existing = None
        if edit_id:
            existing = next((m for m in configured if m.get("id") == edit_id), None)
        if existing is None and kind == "preset" and preset_id:
            existing = next((m for m in configured if m.get("kind") == "preset" and m.get("preset") == preset_id), None)

        requested_url = _restore_model_url(str(payload.get("base_url") or "").strip(), existing)
        if kind == "preset" and not requested_url:
            requested_url = str((PROVIDER_PRESETS.get(preset_id) or {}).get("base_url") or "")
        resolved_key = raw_key
        if not raw_key or "••••" in raw_key:
            resolved_key = service_function(_saved_model_key)(existing, requested_url)
            if not resolved_key:
                raise ValueError("请填写有效的 API 密钥")
        if kind == "preset":
            meta = PROVIDER_PRESETS.get(preset_id)
            if not meta:
                raise ValueError(f"未知的预设提供商: {preset_id}")
            name = str(meta.get("vendor") or preset_id)
            base_url = requested_url
            protocol = str(payload.get("protocol") or "").strip() or "auto"
            default_models = [str(meta.get("default_model") or "")]
        else:
            custom_id = str(payload.get("custom_id") or "").strip()
            if not re.match(r"^[a-z][a-z0-9-]*$", custom_id):
                raise ValueError("Provider ID 需以小写字母开头，仅含小写字母、数字和连字符")
            base_url = requested_url
            if not base_url:
                raise ValueError("请填写自定义 API 地址")
            name = str(payload.get("name") or "").strip() or custom_id
            protocol = str(payload.get("protocol") or "openai").strip()
            default_models = []

        if not _valid_http_url(base_url):
            raise ValueError("API 地址格式无效，需以 http:// 或 https:// 开头")
        if _invalid_header_key(resolved_key):
            raise ValueError("API 密钥包含非法请求头字符")
        mismatch = service_function(check_subscription_endpoint_mismatch)(
            resolved_key,
            base_url,
            provider_id=preset_id or None,
            protocol=None if protocol == "auto" else protocol,
        )
        if mismatch.get("mismatch"):
            return {
                "ok": False,
                "blocked_by_mismatch": True,
                "error": mismatch["reason"],
                "mismatch": mismatch,
                **service_function(_public_models)(store),
            }

        models_in = service_function(dedupe_model_ids)(payload.get("models") or [])
        models = models_in or service_function(dedupe_model_ids)(default_models)
        selected_model = str(payload.get("selected_model") or payload.get("active_model") or "").strip()
        if selected_model:
            models = service_function(dedupe_model_ids)([*models, selected_model])
        chosen_model = selected_model or (models[0] if models else name)
        entry_id = existing.get("id") if existing else (preset_id if kind == "preset" else f"custom_{payload.get('custom_id')}_{int(time.time())}")

        record = {
            "id": entry_id,
            "kind": kind,
            "preset": preset_id if kind == "preset" else str(payload.get("custom_id") or ""),
            "name": name,
            "base_url": base_url,
            "protocol": protocol,
            "retry": str(payload.get("retry") or "default"),
            "models": models,
            "default_model": chosen_model,
            "api_key": resolved_key,
        }

        if existing is not None:
            idx = configured.index(existing)
            configured[idx] = record
        else:
            configured.append(record)

        store["configured"] = configured
        if store.get("active") is None or payload.get("set_active") or (
            isinstance(store.get("active"), dict) and store["active"].get("id") == entry_id
        ):
            store["active"] = {
                "id": entry_id,
                "name": name,
                "model": chosen_model,
            }

        service_function(save_models_store)(store)
        return service_function(get_models_state)()

    raise ValueError(f"不支持的模型操作: {action}")
