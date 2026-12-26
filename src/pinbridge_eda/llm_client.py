"""零第三方依赖 OpenAI 兼容多厂商模型客户端与带门禁自修复评测闭环。"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import posixpath
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

from pinbridge_eda.verifier import verify_generated_header

_CODE_FENCE_RE = re.compile(r"```(?:c|h|cpp)?[ \t]*\r?\n([\s\S]*?)```", re.IGNORECASE)

# 官方订阅套餐专属端点（Token Plan / Coding Plan，零反代直连）
SUBSCRIPTION_ENDPOINTS: dict[str, dict[str, Any]] = {
    "aliyun_qwen": {
        "label": "阿里云百炼 Coding Plan / Token Plan",
        "openai": "https://coding.dashscope.aliyuncs.com/v1",
        "anthropic": "https://coding.dashscope.aliyuncs.com/apps/anthropic",
        "token_plan_example": "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        "key_prefix": "sk-sp-",
    },
    "bytedance_doubao": {
        "label": "火山方舟 Coding Plan",
        "openai": "https://ark.cn-beijing.volces.com/api/coding/v3",
        "anthropic": "https://ark.cn-beijing.volces.com/api/coding",
        "key_prefix": "",
    },
}

# 仅声明标准公开端点与环境变量名称，严禁包含任何真实 API Key
PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "aliyun_qwen": {
        "vendor": "阿里云（通义千问）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "env_key": "DASHSCOPE_API_KEY",
        "default_model": "qwen4-max",
        "supports_vision": True,
        "tier": "flagship",
        "subscription_endpoints": SUBSCRIPTION_ENDPOINTS["aliyun_qwen"],
    },
    "moonshot_kimi": {
        "vendor": "月之暗面（Kimi）",
        "base_url": "https://api.moonshot.cn/v1",
        "env_key": "MOONSHOT_API_KEY",
        "default_model": "kimi-k3.1-pro",
        "supports_vision": True,
        "tier": "flagship",
    },
    "deepseek": {
        "vendor": "DeepSeek（深度求索）",
        "base_url": "https://api.deepseek.com/v1",
        "env_key": "DEEPSEEK_API_KEY",
        "default_model": "deepseek-v4.1-flash-1214",
        "supports_vision": False,
        "tier": "economy",
    },
    "zhipu_glm": {
        "vendor": "智谱AI（GLM）",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "env_key": "ZHIPU_API_KEY",
        "default_model": "glm-5.4",
        "supports_vision": True,
        "tier": "flagship",
    },
    "minimax": {
        "vendor": "MiniMax（稀宇科技）",
        "base_url": "https://api.minimaxi.com/v1",
        "env_key": "MINIMAX_API_KEY",
        "default_model": "MiniMax-M4",
        "supports_vision": True,
        "tier": "flagship",
    },
    "bytedance_doubao": {
        "vendor": "字节跳动（豆包）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "env_key": "ARK_API_KEY",
        "default_model": "doubao-pro-32k",
        "supports_vision": False,
        "tier": "flagship",
        "subscription_endpoints": SUBSCRIPTION_ENDPOINTS["bytedance_doubao"],
    },
    "stepfun": {
        "vendor": "阶跃星辰（StepFun）",
        "base_url": "https://api.stepfun.com/v1",
        "env_key": "STEPFUN_API_KEY",
        "default_model": "step-2-16k",
        "supports_vision": False,
        "tier": "economy",
    },
    "tencent_hunyuan": {
        "vendor": "腾讯（混元）",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "env_key": "HUNYUAN_API_KEY",
        "default_model": "hunyuan-turbos-latest",
        "supports_vision": False,
        "tier": "economy",
    },
    "xiaomi_mimo": {
        "vendor": "小米（MiMo）",
        "base_url": "https://api.xiaomimimo.com/v1",
        "env_key": "XIAOMI_MIMO_API_KEY",
        "default_model": "mimo-v2",
        "supports_vision": False,
        "tier": "economy",
    },
    "openai": {
        "vendor": "OpenAI（GPT）",
        "base_url": "https://api.openai.com/v1",
        "env_key": "OPENAI_API_KEY",
        "default_model": "gpt-6.3-astra",
        "supports_vision": True,
        "tier": "flagship",
    },
    "google_gemini": {
        "vendor": "Google（Gemini）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "env_key": "GEMINI_API_KEY",
        "default_model": "gemini-4-carbon",
        "supports_vision": True,
        "tier": "flagship",
    },
    "anthropic_claude": {
        "vendor": "Anthropic（Claude）",
        "base_url": "https://api.anthropic.com/v1",
        "env_key": "ANTHROPIC_API_KEY",
        "default_model": "claude-sonnet-5-5",
        "supports_vision": True,
        "tier": "flagship",
    },
}


NON_MULTIMODAL_NOTICE_ZH = (
    "当前模型未启用/不支持看图，本次仅完成基于 .epcb2 坐标的排版初筛，未执行 PCB 局部实图视觉复核"
    "（器件空间错层与丝印人工可读性未验证），请人工查看生成的 SVG 局部视图或切换多模态模型复核。"
)


MULTIMODAL_NOT_EXECUTED_NOTICE_ZH = (
    "当前模型支持看图，但离线体检默认仅完成 .epcb2 坐标初筛，尚未执行 AI 实图视觉复核"
    "（器件空间错层与丝印人工可读性未验证），请人工查看下方整板与局部异常视口。"
)


def resolve_model_vision_capability(
    provider_id: str | None = None, model: str | None = None,
    explicit_supports_vision: bool | None = None,
) -> dict[str, Any]:
    name = (model or "").strip().lower()
    capability: bool | str = "unknown"
    if isinstance(explicit_supports_vision, bool):
        capability = explicit_supports_vision
    elif name.startswith(("deepseek-v4", "step-2-", "hunyuan-turbos-")) or name in {
        "deepseek-chat", "deepseek-reasoner", "glm-4-flash",
    }:
        capability = False
    elif name in {"gpt-6-luna", "gemini-4-hydrogen", "claude-opus-5-5", "qwen3.8-flash"}:
        capability = True
    else:
        for preset in PROVIDER_PRESETS.values():
            if preset["default_model"].lower() == name:
                capability = preset["supports_vision"]
                break
    return {
        "provider_id": provider_id, "model": model, "supports_vision": capability,
        "vision_status": {True: "supported", False: "unsupported"}.get(capability, "unknown"),
        "visual_reviewed": False, "honest_degradation": True,
        "visual_review_executed": False, "visual_review_status": "not_executed",
        "multimodal_notice_zh": MULTIMODAL_NOT_EXECUTED_NOTICE_ZH,
        "notice_zh": NON_MULTIMODAL_NOTICE_ZH,
    }


def dedupe_model_ids(models: Iterable[Any]) -> list[str]:
    """去除空白项并保持首次出现顺序去重模型 ID。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in models or ():
        clean = str(item or "").strip()
        if not clean or clean in seen:
            continue
        seen.add(clean)
        result.append(clean)
    return result


def _redact_url_credentials(text: str) -> str:
    text = re.sub(r"(?i)(https?://)[^/?#@\s]+@", r"\1[REDACTED]@", text)
    return re.sub(r"""(?i)(\b(?:api_key|apikey|key|access_token|token)=)[^&#\s"'<>]+""",
                  r"\1[REDACTED]", text)


def _sanitize_secret(text: str, api_key: str = "") -> str:
    """脱敏文本中可能误包含的明文 API Key、常见 sk- 密钥与 Bearer 凭据。"""
    cleaned = str(text or "")
    key_clean = (api_key or "").strip()
    if key_clean:
        cleaned = cleaned.replace(key_clean, "[REDACTED]")
    cleaned = re.sub(r"(?i)(Bearer\s+)[^\s,;\"']+", r"\1[REDACTED]", cleaned)
    cleaned = re.sub(r"(?i)(x-api-key[\"']?\s*[:=]\s*[\"']?)[^\s,;\"']+", r"\1[REDACTED]", cleaned)
    cleaned = re.sub(r"(?i)\bsk-(?:ant-[\w-]+|[\w-]{8,})", "[REDACTED]", cleaned)
    cleaned = _redact_url_credentials(cleaned)
    home = Path.home()
    for prefix in {str(home), home.as_posix(), str(home).replace("\\", "\\\\")}:
        if prefix != home.anchor:
            cleaned = re.sub(re.escape(prefix) + r"""(?=$|[\\/\s"'<>:,;])""", "~", cleaned)
    return re.sub(
        r"""(?i)(?:[a-z]:[\\/]+users[\\/]+|/(?:home|users)/)[^\\/\s"'<>:,;]+""",
        "~", cleaned,
    )


_SENSITIVE_KEYS = {"apikey", "authorization", "xapikey", "accesstoken", "secret", "token",
                   "refreshtoken", "clientsecret", "password", "authtoken"}


def _runtime_secrets() -> list[str]:
    return [value for name, value in os.environ.items()
            if name.upper().endswith(("_API_KEY", "_ACCESS_TOKEN", "_SECRET")) and value]


def sanitize_secrets_in_obj(obj: Any, secrets: Iterable[str] = ()) -> Any:
    """递归脱敏嵌套字典/列表中的敏感密钥与鉴权凭据。"""
    secret_list = [str(s).strip() for s in (secrets or ()) if str(s or "").strip()]
    if isinstance(obj, str):
        out = obj
        for sec in secret_list:
            out = out.replace(sec, "[REDACTED]")
        return _sanitize_secret(out)
    if isinstance(obj, list):
        return [sanitize_secrets_in_obj(item, secret_list) for item in obj]
    if isinstance(obj, dict):
        result = {}
        for k, v in obj.items():
            normalized = str(k).lower().replace("-", "").replace("_", "")
            if normalized in _SENSITIVE_KEYS and isinstance(v, str) and v:
                result[k] = "[REDACTED]"
            else:
                result[k] = sanitize_secrets_in_obj(v, secret_list)
        return result
    return obj


class LlmClientError(RuntimeError):
    """大模型 HTTP 请求或响应解析异常。"""


def _valid_http_url(url: str) -> bool:
    if not isinstance(url, str) or not url or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        host = urllib.parse.unquote(parsed.hostname or "", errors="strict")
        return bool(parsed.scheme in {"http", "https"} and parsed.netloc and host
                    and not re.search(r"[\s\x00-\x1f\x7f\\/?#@]", host)
                    and parsed.username is None and parsed.port != 0)
    except ValueError:  # 非法 IPv6 方括号或端口
        return False


def _invalid_header_key(key: str) -> bool:
    return not isinstance(key, str) or bool(re.search(r"[\x00-\x1f\x7f]|[^\x00-\xff]", key))


def _endpoint_parts(url: str) -> tuple[str, str]:
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return "", ""
    path = urllib.parse.unquote(parsed.path, errors="replace").lower()
    host = urllib.parse.unquote(parsed.hostname or "").lower().rstrip(".")
    return host, posixpath.normpath("/" + path.lstrip("/"))


def is_subscription_api_key(api_key: str) -> bool:
    """大小写无关判断密钥是否属于 Coding Plan / Token Plan 订阅密钥（sk-sp-）。"""
    key = (api_key or "").strip().strip("'\"").strip()
    key = re.sub(r"(?i)^bearer\s+", "", key).strip("'\"").strip()
    return key.lower().startswith("sk-sp-")


def is_subscription_endpoint(base_url: str) -> bool:
    """判断给定 Base URL 是否为官方 Coding Plan / Token Plan 订阅专属端点。"""
    host, path = _endpoint_parts(base_url)
    if any(tag in host for tag in ("coding.dashscope", "coding-intl.dashscope", "token-plan")):
        return True
    if any(seg in path for seg in ("/apps/anthropic", "/api/coding", "/token-plan", "/coding/v")):
        return True
    return False


def check_benchmark_eligibility(api_key: str, base_url: str) -> tuple[bool, str]:
    """统一跑分合规资格校验：拦截所有大小写 sk-sp- 变体与订阅专属端点。"""
    if is_subscription_api_key(api_key) or is_subscription_endpoint(base_url):
        return (
            False,
            "合规拦截：检测到 Token Plan / Coding Plan 订阅密钥（sk-sp-）或订阅专属端点。"
            "订阅套餐仅限个人在官方许可编程宿主内交互使用，严禁用于 bench 自动化批量压测；"
            "压测请改用按量 API Key 与标准按量端点。",
        )
    return True, ""


def check_subscription_endpoint_mismatch(
    api_key: str,
    base_url: str,
    provider_id: str | None = None,
    protocol: str | None = None,
) -> dict[str, Any]:
    """检测订阅套餐密钥（如 sk-sp-）是否误指向了普通按量付费端点。"""
    key_clean = (api_key or "").strip()
    url_clean = (base_url or "").strip()
    is_sub_key = is_subscription_api_key(key_clean)
    is_sub_url = is_subscription_endpoint(url_clean) if url_clean else False

    if is_sub_key and not is_sub_url:
        host, _ = _endpoint_parts(url_clean)
        target_pid = "bytedance_doubao" if (provider_id == "bytedance_doubao" or "volces.com" in host) else "aliyun_qwen"
        sub_cfg = SUBSCRIPTION_ENDPOINTS[target_pid]
        proto_key = "anthropic" if protocol == "anthropic" else "openai"
        recommended = str(sub_cfg.get(proto_key) or sub_cfg["openai"])
        return {
            "mismatch": True,
            "is_subscription_key": True,
            "is_subscription_endpoint": False,
            "reason": "检测到订阅套餐密钥（sk-sp-），但当前 API 地址指向按量付费端点，继续使用可能导致额外扣费或鉴权失败。",
            "recommended_provider": target_pid,
            "recommended_base_url": recommended,
            "recommended_endpoints": sub_cfg,
        }

    return {
        "mismatch": False,
        "is_subscription_key": is_sub_key,
        "is_subscription_endpoint": is_sub_url,
    }


def _is_native_anthropic_endpoint(base_url: str, protocol: str | None = None) -> bool:
    if protocol == "anthropic":
        return True
    if protocol == "openai":
        return False
    host, path = _endpoint_parts(base_url)
    if host == "api.anthropic.com" and "/openai" not in path and "/chat/completions" not in path:
        return True
    if "/apps/anthropic" in path:
        return True
    if host.endswith("volces.com") and path.endswith("/api/coding"):
        return True
    return False


def _open_url(req: urllib.request.Request, timeout: int = 12):
    """封装标准库 urlopen 以便单测精准隔离而不影响本地测试客户端。"""
    return urllib.request.urlopen(req, timeout=timeout)


def _model_opener(proxy_url: str | None):
    if proxy_url is None:
        return urllib.request.build_opener()
    proxy = proxy_url.strip()
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))


def _model_endpoint(base_url: str, suffix: str) -> str:
    parts = urllib.parse.urlsplit(base_url)
    path = parts.path.rstrip("/")
    return parts._replace(path=path if path.endswith(suffix) else path + suffix).geturl()


def _add_auth(req: urllib.request.Request, key: str, is_anthropic: bool) -> None:
    # 凭据只发给配置的端点，不随 urllib 重定向转发。
    if is_anthropic:
        req.add_unredirected_header("x-api-key", key)
    else:
        req.add_unredirected_header("Authorization", f"Bearer {key}")


def _extract_discovered_model_ids(payload: Any) -> list[str]:
    """兼容解析 OpenAI / Anthropic / Gemini 格式的 /models 响应体。"""
    items: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            items = payload["data"]
        elif isinstance(payload.get("models"), list):
            items = payload["models"]
    elif isinstance(payload, list):
        items = payload

    extracted: list[str] = []
    for entry in items:
        raw_id = ""
        if isinstance(entry, str):
            raw_id = entry
        elif isinstance(entry, dict):
            raw_id = str(entry.get("id") or entry.get("name") or entry.get("model") or "")
        raw_id = raw_id.strip()
        if raw_id.startswith("models/"):
            raw_id = raw_id[len("models/"):]
        if raw_id:
            extracted.append(raw_id)
    return dedupe_model_ids(extracted)


def discover_models(
    base_url: str,
    api_key: str,
    *,
    provider_id: str | None = None,
    protocol: str | None = None,
    timeout_sec: int = 12,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    """拉取远端可用模型清单（去重并按字母序排序），不支持 /models 时温和提示改用手动添加。"""
    pid = str(provider_id or "").strip()
    preset_url = str((PROVIDER_PRESETS.get(pid) or {}).get("base_url") or "").strip()
    effective_url = (base_url or "").strip() or preset_url
    key_clean = (api_key or "").strip()

    def _fallback(reason: str, message: str) -> dict[str, Any]:
        return {
            "ok": True,
            "source": "fallback",
            "fallback": True,
            "models": [],
            "count": 0,
            "reason": reason,
            "message": _sanitize_secret(message, key_clean),
        }

    if not _valid_http_url(effective_url):
        return _fallback("invalid_base_url", "未检测到有效的 API 地址；若需填写模型，请使用下方手动添加模型 ID。")
    if _invalid_header_key(api_key or ""):
        return _fallback("invalid_api_key", "API 密钥包含非法请求头字符。")

    mismatch = check_subscription_endpoint_mismatch(
        key_clean,
        effective_url,
        provider_id=pid or None,
        protocol=protocol,
    )
    if mismatch.get("mismatch"):
        return {
            "ok": False,
            "blocked_by_mismatch": True,
            "source": "blocked",
            "fallback": False,
            "models": [],
            "count": 0,
            "mismatch": mismatch,
            "message": _sanitize_secret(str(mismatch.get("reason") or ""), key_clean),
        }

    if not key_clean:
        return _fallback(
            "missing_api_key",
            "请先填写 API 密钥后再检测；若当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。",
        )

    models_url = _model_endpoint(effective_url, "/models")
    is_anthropic = _is_native_anthropic_endpoint(effective_url, protocol=protocol)
    headers: dict[str, str] = {"Accept": "application/json"}
    if is_anthropic:
        headers["anthropic-version"] = "2023-06-01"

    try:
        req = urllib.request.Request(models_url, method="GET", headers=headers)
        _add_auth(req, key_clean, is_anthropic)
        open_url = _open_url if proxy_url is None else _model_opener(proxy_url).open
        with open_url(req, timeout=timeout_sec) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        code = getattr(exc, "code", 0)
        try:
            exc.close()
        except (OSError, http.client.HTTPException):
            pass
        return _fallback(
            f"http_{code}",
            "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。",
        )
    except (OSError, http.client.HTTPException, ValueError):
        return _fallback(
            "network_error",
            "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。",
        )

    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        return _fallback(
            "invalid_json",
            "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。",
        )

    raw_models = _extract_discovered_model_ids(payload)
    if not raw_models:
        return _fallback(
            "empty_list",
            "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。",
        )

    sorted_models = sorted(raw_models, key=lambda m: m.lower())
    return {
        "ok": True,
        "source": "remote",
        "fallback": False,
        "models": sorted_models,
        "count": len(sorted_models),
        "message": f"已检测到 {len(sorted_models)} 个可用模型，可在下方搜索并勾选选用。",
    }


def _extract_message_text(raw_content: Any) -> str:
    """兼容提取 OpenAI 字符串或分段 content block 列表中的纯文本。"""
    if raw_content is None:
        return ""
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts: list[str] = []
        for blk in raw_content:
            if isinstance(blk, str):
                parts.append(blk)
            elif isinstance(blk, dict):
                btype = blk.get("type")
                if btype in (None, "text", "output_text") and blk.get("text") is not None:
                    parts.append(str(blk.get("text")))
        return "".join(parts)
    return str(raw_content)


def _parse_sse_stream_lines(
    lines_iter: Iterable[Any],
    is_anthropic: bool,
    fallback_model: str = "",
    deadline: float | None = None,
    api_key: str = "",
) -> tuple[str, str, dict[str, Any], bool, bool, str | None]:
    """逐行解析 OpenAI / Anthropic SSE 流式响应，忽略思维链并记录结束与截断状态。"""
    parts: list[str] = []
    resolved_model = fallback_model
    usage: dict[str, Any] = {}
    hit_deadline = False
    saw_done = False
    finish_reason: str | None = None

    for raw_line in lines_iter:
        if deadline is not None and time.perf_counter() > deadline:
            hit_deadline = True
            break
        if isinstance(raw_line, bytes):
            try:
                line = raw_line.decode("utf-8").strip()
            except UnicodeDecodeError:
                raise LlmClientError("模型流式响应非有效 UTF-8") from None
        else:
            line = str(raw_line or "").strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str:
            continue
        if data_str == "[DONE]":
            saw_done = True
            break
        try:
            evt = json.loads(data_str)
        except (ValueError, RecursionError):
            raise LlmClientError("模型流式响应事件非有效 JSON") from None
        if not isinstance(evt, dict):
            raise LlmClientError("模型流式响应事件结构异常（非 JSON 对象）")
        if evt.get("error"):
            err_obj = evt["error"]
            err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
            raise LlmClientError(_sanitize_secret(f"模型流式返回错误: {err_msg or '未知错误'}", api_key))

        if is_anthropic:
            etype = str(evt.get("type") or "")
            if etype == "message_start":
                msg = evt.get("message") or {}
                if isinstance(msg, dict):
                    if msg.get("model"):
                        resolved_model = str(msg["model"])
                    if isinstance(msg.get("usage"), dict):
                        usage.update(msg["usage"])
            elif etype == "content_block_delta":
                delta = evt.get("delta") or {}
                if isinstance(delta, dict) and delta.get("type") in (None, "text_delta") and delta.get("text") is not None:
                    parts.append(str(delta.get("text")))
            elif etype == "message_delta":
                delta = evt.get("delta")
                if isinstance(delta, dict) and delta.get("stop_reason"):
                    finish_reason = str(delta["stop_reason"])
                if isinstance(evt.get("usage"), dict):
                    usage.update(evt["usage"])
            elif etype == "message_stop":
                saw_done = True
        else:
            if evt.get("model"):
                resolved_model = str(evt["model"])
            if isinstance(evt.get("usage"), dict):
                usage = evt["usage"]
            choices = evt.get("choices")
            if choices is not None:
                if not isinstance(choices, list):
                    raise LlmClientError("模型流式响应 choices 字段格式异常")
                if choices:
                    if not isinstance(choices[0], dict):
                        raise LlmClientError("模型流式响应 choice 项格式异常")
                    if choices[0].get("finish_reason"):
                        finish_reason = str(choices[0]["finish_reason"])
                    delta = choices[0].get("delta")
                    if delta is not None:
                        if not isinstance(delta, dict):
                            raise LlmClientError("模型流式响应 delta 字段格式异常")
                        if delta.get("content") is not None:
                            text_piece = _extract_message_text(delta.get("content"))
                            if text_piece:
                                parts.append(text_piece)
                    elif isinstance(choices[0].get("message"), dict):
                        msg_text = _extract_message_text(choices[0]["message"].get("content"))
                        if msg_text and not parts:
                            parts.append(msg_text)

    if deadline is not None and not hit_deadline and time.perf_counter() > deadline:
        hit_deadline = True
    return "".join(parts), resolved_model, usage, hit_deadline, saw_done, finish_reason


def _validate_sse_completion(
    hit_deadline: bool,
    saw_done: bool,
    finish_reason: str | None,
    total_budget: float | None,
) -> None:
    if hit_deadline:
        raise LlmClientError(
            f"模型生成总耗时超过 {int(total_budget or 0)}s，流式输出未正常完成，已自动中止。建议切换响应更快的模型。"
        )
    if finish_reason in {"length", "max_tokens"}:
        raise LlmClientError(f"模型流式输出因达到长度上限被截断（{finish_reason}），请重试或调大输出上限。")
    if not saw_done and finish_reason not in {"stop", "end_turn"}:
        raise LlmClientError("模型流式响应异常提前中断（未收到结束标记 [DONE]）")


def chat_completion(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    timeout_sec: int = 120,
    temperature: float = 0.1,
    proxy_url: str | None = None,
    protocol: str | None = None,
    stream: bool = True,
    retry_policy: str = "default",
    max_total_sec: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """使用标准库 urllib 调用 OpenAI 兼容或原生 Anthropic Messages 接口（只要流式持续输出绝不中断）。"""
    if not _valid_http_url(base_url):
        raise LlmClientError("API 地址格式无效，需以 http:// 或 https:// 开头且包含有效主机名")
    if _invalid_header_key(api_key):
        raise LlmClientError("API 密钥包含非法请求头字符")
    mismatch = check_subscription_endpoint_mismatch(api_key, base_url, protocol=protocol)
    if mismatch.get("mismatch"):
        raise LlmClientError(
            f"{mismatch['reason']} 请改用订阅专属端点: {mismatch['recommended_base_url']}"
        )

    is_anthropic = _is_native_anthropic_endpoint(base_url, protocol=protocol)
    endpoint = _model_endpoint(base_url, "/messages" if is_anthropic else "/chat/completions")

    if is_anthropic:
        system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        chat_messages = [
            {"role": m.get("role", "user"), "content": m.get("content", "")}
            for m in messages
            if m.get("role") != "system"
        ]
        base_body_dict: dict[str, Any] = {
            "model": model,
            "max_tokens": int(max_tokens) if max_tokens is not None else 8192,
            "temperature": temperature,
            "messages": chat_messages,
        }
        if system_parts:
            base_body_dict["system"] = "\n\n".join(system_parts)
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json",
            "anthropic-version": "2023-06-01",
        }
    else:
        base_body_dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            base_body_dict["max_tokens"] = int(max_tokens)
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json",
        }

    try:
        opener = _model_opener(proxy_url)
    except (ValueError, OSError, http.client.HTTPException):
        raise LlmClientError("无法初始化模型 HTTP 客户端，请检查代理配置") from None

    policy = (retry_policy or "default").strip().lower()
    max_attempts = 1 if policy == "none" else (3 if policy == "all" else 2)
    transient_codes = {408, 429, 500, 502, 503, 504}
    use_stream = bool(stream)
    started = time.perf_counter()
    total_budget = max(0.01, float(max_total_sec)) if max_total_sec is not None else None
    deadline = (started + total_budget) if total_budget is not None else None

    def _is_timeout_exc(exc: BaseException) -> bool:
        if isinstance(exc, (TimeoutError, socket.timeout)):
            return True
        if isinstance(exc, urllib.error.URLError):
            reason = getattr(exc, "reason", None)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                return True
        return "timed out" in str(exc).lower()

    attempt = 1
    param_adjustments = 0
    while attempt <= max_attempts:
        attempt_started = time.perf_counter()
        if deadline is not None:
            remaining = deadline - attempt_started
            if remaining <= 0:
                raise LlmClientError(
                    f"模型生成总耗时已超过 {int(total_budget or 0)}s 上限，已自动中止。建议在「模型设置」切换响应更快的模型后重试。"
                )
            req_timeout = min(float(timeout_sec), remaining)
        else:
            req_timeout = float(timeout_sec)

        body_dict = dict(base_body_dict)
        if use_stream:
            body_dict["stream"] = True
        try:
            payload = json.dumps(body_dict, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(endpoint, data=payload, method="POST", headers=headers)
            _add_auth(req, api_key, is_anthropic)
            with opener.open(req, timeout=req_timeout) as resp:
                resp_headers = getattr(resp, "headers", None)
                ctype = ""
                if resp_headers is not None:
                    ctype = str(resp_headers.get("Content-Type") or "").lower()
                if "text/event-stream" in ctype and callable(getattr(resp, "readline", None)):
                    def _iter_lines() -> Iterable[bytes]:
                        while True:
                            if deadline is not None and time.perf_counter() > deadline:
                                break
                            line = resp.readline()
                            if not line:
                                break
                            yield line

                    content, resolved_model, usage, hit_deadline, saw_done, finish_reason = _parse_sse_stream_lines(
                        _iter_lines(),
                        is_anthropic=is_anthropic,
                        fallback_model=model,
                        deadline=deadline,
                        api_key=api_key,
                    )
                    _validate_sse_completion(hit_deadline, saw_done, finish_reason, total_budget)
                    latency_ms = round((time.perf_counter() - started) * 1000, 1)
                    return {
                        "content": content,
                        "model": resolved_model or model,
                        "usage": usage,
                        "latency_ms": latency_ms,
                    }

                body_text = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            try:
                err_body = _sanitize_secret(exc.read().decode("utf-8", errors="replace"), api_key)
            except (http.client.HTTPException, OSError, ValueError):
                err_body = "无法读取 HTTP 错误响应"
            finally:
                try:
                    exc.close()
                except Exception:  # noqa: BLE001
                    pass
            attempt_elapsed = time.perf_counter() - attempt_started
            err_lower = err_body.lower()
            has_budget = (deadline is None) or ((deadline - time.perf_counter()) > 5.0)
            if exc.code in {400, 422} and param_adjustments < 2 and has_budget:
                if "temperature" in base_body_dict and "temperature" in err_lower:
                    base_body_dict.pop("temperature", None)
                    param_adjustments += 1
                    continue
                if use_stream and "stream" in err_lower:
                    use_stream = False
                    param_adjustments += 1
                    continue

            retryable = (policy == "all") or (policy == "default" and exc.code in transient_codes)
            has_full_retry_budget = (deadline is None) or ((deadline - time.perf_counter()) > 15.0)
            if retryable and attempt < max_attempts and attempt_elapsed < 25.0 and has_full_retry_budget:
                attempt += 1
                time.sleep(1.0)
                continue
            raise LlmClientError(f"HTTP {exc.code} 请求失败: {err_body[:300]}") from None
        except (TimeoutError, socket.timeout, http.client.IncompleteRead, urllib.error.URLError, OSError) as exc:
            attempt_elapsed = time.perf_counter() - attempt_started
            has_full_retry_budget = (deadline is None) or ((deadline - time.perf_counter()) > 15.0)
            if attempt < max_attempts and attempt_elapsed < 25.0 and has_full_retry_budget:
                attempt += 1
                time.sleep(1.0)
                continue
            if _is_timeout_exc(exc):
                raise LlmClientError(
                    f"模型连续 {timeout_sec}s 无任何新数据返回（已耗时 {int(attempt_elapsed)}s），可能上游服务或代理卡断。建议重试或在「模型设置」切换更稳定的模型。"
                ) from None
            reason_txt = getattr(exc, "reason", None) or str(exc)
            raise LlmClientError(_sanitize_secret(f"网络连接失败: {reason_txt}", api_key)) from None
        except (http.client.HTTPException, ValueError) as exc:
            raise LlmClientError(f"模型 HTTP 请求或响应无效: {type(exc).__name__}") from None

        stripped_text = body_text.lstrip()
        if stripped_text.startswith("data:"):
            content, resolved_model, usage, hit_deadline, saw_done, finish_reason = _parse_sse_stream_lines(
                stripped_text.splitlines(),
                is_anthropic=is_anthropic,
                fallback_model=model,
                deadline=deadline,
                api_key=api_key,
            )
            _validate_sse_completion(hit_deadline, saw_done, finish_reason, total_budget)
            latency_ms = round((time.perf_counter() - started) * 1000, 1)
            return {
                "content": content,
                "model": resolved_model or model,
                "usage": usage,
                "latency_ms": latency_ms,
            }

        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        try:
            data = json.loads(body_text)
        except (ValueError, RecursionError):
            raise LlmClientError("响应非有效 JSON") from None

        if not isinstance(data, dict):
            raise LlmClientError("模型响应 JSON 顶层结构异常（非对象）")
        if data.get("error"):
            err_obj = data.get("error")
            err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
            raise LlmClientError(_sanitize_secret(f"模型返回错误: {err_msg or '未知错误'}", api_key))

        content = ""
        if is_anthropic:
            if data.get("stop_reason") == "max_tokens":
                raise LlmClientError("模型输出因达到长度上限被截断（max_tokens）")
            blocks = data.get("content")
            if not isinstance(blocks, list):
                raise LlmClientError("模型响应缺少有效的 content 列表")
            content = "".join(
                str(b.get("text") or "")
                for b in blocks
                if isinstance(b, dict) and b.get("type") in (None, "text", "output_text")
            )
        else:
            choices = data.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise LlmClientError("模型响应缺少有效的 choices 字段")
            if choices[0].get("finish_reason") == "length":
                raise LlmClientError("模型输出因达到长度上限被截断（length）")
            msg_obj = choices[0].get("message")
            if not isinstance(msg_obj, dict):
                raise LlmClientError("模型响应缺少有效的 message 对象")
            content = _extract_message_text(msg_obj.get("content"))

        raw_usage = data.get("usage")
        return {
            "content": content,
            "model": str(data.get("model") or model),
            "usage": raw_usage if isinstance(raw_usage, dict) else {},
            "latency_ms": latency_ms,
        }

    raise LlmClientError("模型请求未完成，请重试。")


def _build_prompt_macro_prefix_map(signal_pins: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    """Mirror firmware_gen._build_pin_ident_map without importing the generator."""
    def ident(value: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", value.strip()).strip("_").upper() or "SIGNAL"
        return f"NET_{cleaned}" if cleaned[0].isdigit() else cleaned

    used: set[str] = set()
    mapping = {}
    for pin in signal_pins:
        num, net = str(pin.get("pin_num") or ""), str(pin.get("net") or "")
        prefix = f"PIN_{ident(net)}"
        if prefix in used:
            prefix += f"_P{ident(num)}"
        used.add(prefix)
        mapping[num, net] = prefix
    return mapping


def build_compact_topology_prompt(analysis: dict[str, Any]) -> list[dict[str, str]]:
    """将全板网表拓扑与体检压缩为低 Token 提示词，约束模型严禁编造引脚。"""
    mcu = analysis.get("mcu") or {}
    signal_pins = [
        {
            "pin_num": p["pin_num"],
            "pin_name": p["pin_name"],
            "net": p["net"],
            "role": p["role"],
            **({"software_gpio": p["software_gpio"]} if "software_gpio" in p else {}),
            **({"user_confirmed": True} if p.get("user_confirmed") is True else {}),
            "peers": [f"{x['designator']}({x['name']})" for x in (p.get("peers") or [])[:3]],
        }
        for p in (mcu.get("pins") or [])
        if p.get("net") is not None and p.get("role") != "POWER"
    ]
    prefixes = _build_prompt_macro_prefix_map(signal_pins)
    for pin in signal_pins:
        pin["macro_prefix"] = prefixes[str(pin["pin_num"] or ""), str(pin["net"] or "")]
    compact_context = {
        "project_name": analysis.get("project_name"),
        "mcu": {
            "designator": mcu.get("designator"),
            "name": mcu.get("name"),
            "footprint": mcu.get("footprint"),
        },
        "signal_pins": signal_pins,
        "diagnostics": (analysis.get("diagnostics") or {}).get("issues", []),
    }

    system_msg = (
        "你是嵌入式硬件协同专家。请严格依据给定的主控引脚拓扑 JSON 生成 C 语言 `board_pins.h` 头文件。\n"
        "硬性约束：\n"
        "1. 必须包含 `#ifndef ...` / `#define ...` / `#endif` 头文件守卫。\n"
        "2. 每个已连信号引脚优先使用给定的 macro_prefix，必须生成 `#define <macro_prefix>_NUM <pin> /* @pinbridge pin=<pin_num> net=<net> */`。\n"
        "3. 严禁虚构任何不在 JSON 中的引脚号或网络名，必须覆盖全部 signal_pins。\n"
        "4. 将完整头文件放在单个 ```c 代码块内输出。"
    )
    user_msg = "请根据以下确定性网表拓扑 JSON 生成 `board_pins.h`：\n" + json.dumps(
        compact_context, ensure_ascii=False, indent=2
    )
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def _extract_code_block(text: str) -> str:
    """稳健提取代码围栏内容：容忍嵌套三反引号注释与多代码块，拦截未闭合半截断围栏。"""
    raw = text or ""
    lines = raw.splitlines()
    blocks: list[tuple[str, str]] = []
    in_fence = False
    fence_lang = ""
    buf: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not in_fence:
            m = re.match(r"^```([A-Za-z0-9_+-]*)\s*$", stripped)
            if m:
                in_fence = True
                fence_lang = m.group(1).strip().lower()
                buf = []
                continue
        else:
            if stripped == "```":
                blocks.append((fence_lang, "\n".join(buf).strip()))
                in_fence = False
                fence_lang = ""
                buf = []
                continue
            buf.append(line)

    if blocks:
        def _score(item: tuple[str, str]) -> tuple[int, int, int]:
            lang, body = item
            is_c_lang = 1 if lang in {"c", "h", "cpp", ""} else 0
            has_c_markers = 1 if any(k in body for k in ("#ifndef", "#include", "@pinbridge", "int main")) else 0
            return (has_c_markers, is_c_lang, len(body))

        _best_lang, best_body = max(blocks, key=_score)
        return best_body

    if in_fence:
        return ""
    return raw.strip()


def _unwrap_markdown_fence(text: str) -> str:
    stripped = (text or "").strip()
    m = re.match(r"^```(?:markdown|md)?[ \t]*\r?\n([\s\S]*?)\r?\n```\s*$", stripped, re.IGNORECASE)
    return m.group(1).strip() if m else stripped


def build_bringup_source_prompt(analysis: dict[str, Any], board_pins_h: str) -> list[dict[str, str]]:
    """根据真实拓扑极性与已核验的 board_pins.h 构造 ANSI C 板级自检代码 Prompt。"""
    mcu = analysis.get("mcu") or {}
    signal_pins = [
        {
            "pin_num": p.get("pin_num"),
            "pin_name": p.get("pin_name"),
            "net": p.get("net"),
            "role": p.get("role"),
            "active_polarity": p.get("active_polarity"),
            "exclude_from_bringup": bool(p.get("exclude_from_bringup")),
            "user_confirmed": bool(p.get("user_confirmed")),
            "software_gpio": p.get("software_gpio"),
            "polarity_summary": p.get("polarity_summary"),
            "drive_hints": p.get("drive_hints"),
            "peers": [f"{x.get('designator')}({x.get('name')})" for x in (p.get("peers") or [])[:4]],
        }
        for p in (mcu.get("pins") or [])
        if p.get("net") is not None and p.get("role") != "POWER"
    ]
    context = {
        "project_name": analysis.get("project_name"),
        "mcu": {
            "designator": mcu.get("designator"),
            "name": mcu.get("name"),
            "footprint": mcu.get("footprint"),
        },
        "signal_pins": signal_pins,
    }
    system_msg = (
        "你是资深嵌入式固件工程师。请严格依据给定的 `board_pins.h` 与主控外设拓扑 JSON，"
        "生成板级最小上电自检 C 程序 `bringup_test.c`。\n"
        "硬性约束：\n"
        "1. 开头必须 `#include \"board_pins.h\"`，严禁重定义宏或虚构 `board_pins.h` 中不存在的宏名与引脚。\n"
        "2. 严格兼容 ANSI C / SDCC：所有局部变量声明必须放在函数或 `{}` 代码块最开头；禁止变长数组。\n"
        "3. 使用 `#ifndef PINBRIDGE_HAL_PROVIDED` 隔离底层 HAL 桩函数；未对接真实硬件时所有桩默认返回 `-100`（仅 `#ifdef PINBRIDGE_SIMULATION_ONLY` 可模拟）；"
        "目视 LED/手动按键等无法自动闭环自证的阶段返回 `PINBRIDGE_STATUS_MANUAL_CHECK (2)`，严禁伪报 PASS；并必须包含 `int main(void)` 入口。\n"
        "4. 凡 `software_gpio` 为 `false` 的专用硬件脚（晶振/SWD/USB/NRST/BOOT0 等），严禁调用任何 GPIO 读写或配置函数。\n"
        "5. exclude_from_bringup: true 的引脚仅可在注释说明，严禁 GPIO/I2C/SPI 探测。"
        "I2C 任一 SCL/SDA 或其他信号被排除时跳过整条总线。SPI 共享信号或全部 CS 被排除时"
        "跳过整条总线，禁止回退默认探测。部分 CS 被排除时仅探测剩余可用片选。\n"
        "6. active_polarity 为 UNKNOWN 的 LED 禁止主动输出驱动，标记 MANUAL_CHECK。\n"
        "7. 只输出单个 ```c 代码块，不要附加长篇解释。"
    )
    user_msg = (
        "已核验通过的 `board_pins.h`：\n```c\n"
        + board_pins_h
        + "\n```\n\n真实外设拓扑与极性摘要 JSON：\n"
        + json.dumps(context, ensure_ascii=False, indent=2)
    )
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def build_engineering_report_prompt(
    analysis: dict[str, Any],
    drc_zh: list[dict[str, Any]],
    verify_res: dict[str, Any],
    syntax_res: dict[str, Any],
    model_name: str = "",
) -> list[dict[str, str]]:
    """根据真实分析、体检、BOM 与校验结果构造中文工程诊断报告 Prompt。"""
    mcu = analysis.get("mcu") or {}
    diag = analysis.get("diagnostics") or {}
    signal_pins = [
        {
            "pin_num": p.get("pin_num"),
            "pin_name": p.get("pin_name"),
            "net": p.get("net"),
            "role": p.get("role"),
            "active_polarity": p.get("active_polarity"),
            "exclude_from_bringup": bool(p.get("exclude_from_bringup")),
            "user_confirmed": bool(p.get("user_confirmed")),
            "polarity_summary": p.get("polarity_summary"),
            "peers": [f"{x.get('designator')}({x.get('name')})" for x in (p.get("peers") or [])[:3]],
        }
        for p in (mcu.get("pins") or [])
        if p.get("net") is not None and p.get("role") != "POWER"
    ]
    layout = analysis.get("layout_check") or {}
    report_ctx = {
        "visual_review_executed": bool(layout.get("visual_review_executed", False)),
        "visual_review_status": layout.get("visual_review_status") or "skipped",
        "project_name": analysis.get("project_name"),
        "model": model_name or "configured-llm",
        "component_count": analysis.get("component_count", 0),
        "net_count": analysis.get("net_count", 0),
        "unconnected_pin_count": analysis.get("unconnected_pin_count", 0),
        "pcb_skipped": bool(analysis.get("pcb_skipped")),
        "mcu": {
            "designator": mcu.get("designator"),
            "name": mcu.get("name"),
            "footprint": mcu.get("footprint"),
            "lcsc_id": mcu.get("lcsc_id"),
            "connected_pins": mcu.get("connected_pins"),
            "total_pins": mcu.get("total_pins"),
        }
        if mcu
        else None,
        "signal_pins": signal_pins,
        "drc_issues": drc_zh,
        "part_class_summary": diag.get("part_class_summary") or {},
        "power_on_review": analysis.get("power_on_review"),
        "verification": verify_res,
        "syntax_check": syntax_res,
    }
    system_msg = (
        "你是资深硬件系统审查工程师。请严格依据提供的真实解析、校验与编译 JSON 生成中文 Markdown 格式《工程诊断与上电核查报告》（`report.md`）。\n"
        "硬性约束：\n"
        "1. 严禁虚构不存在的器件位号、引脚号、网络名或测试结果；统计数字、覆盖率与编译结果必须严格忠实于输入 JSON。\n"
        "2. 报告开头必须包含能力边界与人工复核声明：> 大模型辅助生成 · 仅供参考，不替代原生原理图/PCB ERC/DRC 与原厂数据手册核验，打样与首次上电前请务必人工复核。\n"
        "声明中必须逐字写明：未联网核验原厂数据手册，待人工确认。\n"
        "3. 结构清晰专业，按顺序涵盖：工程总览、主控引脚与总线/极性分析、电气体检与上电前安全复核清单、网表与 C 语法校验结论、嘉立创 BOM / SMT 贴片建议。"
    )
    user_msg = "请根据以下工程真值与校验实测数据输出完整 `report.md`：\n" + json.dumps(
        report_ctx, ensure_ascii=False, indent=2
    )
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


ADVANCED_FEATURES: dict[str, dict[str, str]] = {
    "power_safety": {
        "title": "上电前安全核查",
        "filename": "power_safety_checklist.md",
        "content_type": "markdown",
        "eta": "约 2–4 分钟",
        "desc": "通电前电源对地短路测量顺序、上下拉状态与调试口接线核对",
    },
    "peripheral_driver": {
        "title": "外设驱动模板",
        "filename": "peripheral_drivers_template.c",
        "content_type": "c",
        "eta": "约 4–8 分钟",
        "desc": "基于识别出的传感器与总线，生成可直接补全业务的初始化驱动模板",
    },
    "bom_optimize": {
        "title": "BOM 优化与替代建议",
        "filename": "bom_optimization.md",
        "content_type": "markdown",
        "eta": "约 2–4 分钟",
        "desc": "排查立创扩展库阻容合并方案与常用器件替代型号",
    },
}


def build_advanced_feature_prompt(
    feature_id: str,
    analysis: dict[str, Any],
    board_pins_h: str = "",
) -> list[dict[str, str]]:
    """基于工程真实拓扑/网表/器件摘要按功能瘦身构造 3 项高级功能提示词，严禁脱离网表编造。"""
    if feature_id not in ADVANCED_FEATURES:
        raise ValueError(f"不支持的高级功能类型: {feature_id}")

    mcu = analysis.get("mcu") or {}
    signal_pins = [
        {
            "pin_num": p.get("pin_num"),
            "pin_name": p.get("pin_name"),
            "net": p.get("net"),
            "role": p.get("role"),
            "active_polarity": p.get("active_polarity"),
            "exclude_from_bringup": bool(p.get("exclude_from_bringup")),
            "user_confirmed": bool(p.get("user_confirmed")),
            "software_gpio": p.get("software_gpio"),
            "peers": [
                f"{x.get('designator')}({x.get('name')})"
                for x in (p.get("peers") or [])[:4]
            ],
            "polarity_summary": p.get("polarity_summary"),
            "drive_hints": p.get("drive_hints"),
        }
        for p in (mcu.get("pins") or [])
        if p.get("net") is not None and p.get("role") != "POWER"
    ]
    power_pins = [
        {
            "pin_num": p.get("pin_num"),
            "pin_name": p.get("pin_name"),
            "net": p.get("net"),
        }
        for p in (mcu.get("pins") or [])
        if p.get("net") is not None and p.get("role") == "POWER"
    ][:32]

    comps_raw = (analysis.get("layout_preview") or {}).get("components") or []
    diag = analysis.get("diagnostics") or {}
    mcu_brief = (
        {
            "designator": mcu.get("designator"),
            "name": mcu.get("name"),
            "footprint": mcu.get("footprint"),
            "lcsc_id": mcu.get("lcsc_id"),
        }
        if mcu
        else None
    )

    if feature_id == "power_safety":
        power_kw_re = re.compile(r"(LDO|BUCK|BOOST|DCDC|REG|PMIC|USB|TYPE-?C|POWER|TVS|ESD|DIODE|LED|SW|KEY|VCC|VDD|5V|3V3|1V8|BAT)", re.IGNORECASE)
        key_comps = [
            {
                "designator": c.get("designator"),
                "name": c.get("name"),
                "footprint": c.get("footprint"),
                "part_class": c.get("part_class"),
            }
            for c in comps_raw
            if re.match(r"^(U|Q|D|J|F|L|FB|SW|K)\d+", str(c.get("designator") or ""), re.IGNORECASE)
            or power_kw_re.search(str(c.get("name") or ""))
        ][:40]
        key_signals = [
            p for p in signal_pins
            if p.get("polarity_summary") or p.get("role") in {"I2C", "SPI", "UART", "BUTTON", "LED", "SWD", "USB", "BOOT"}
        ][:40]
        context = {
            "project_name": analysis.get("project_name"),
            "component_count": analysis.get("component_count", 0),
            "net_count": analysis.get("net_count", 0),
            "mcu": mcu_brief,
            "power_pins": power_pins,
            "key_signal_pins": key_signals,
            "power_on_review": analysis.get("power_on_review"),
            "issues": diag.get("issues") or [],
            "key_components": key_comps,
        }
        system_msg = (
            "你是资深硬件调试工程师。请严格依据提供的真实原理图拓扑、供电引脚、极性摘要与关键器件，"
            "输出精准且直给精炼的中文 Markdown《上电前安全核查清单》（紧凑条目与表格为主，去掉空洞寒暄，但**准确性第一，绝不遗漏真实电源轨与风险项**）。\n"
            "硬性约束：\n"
            "1. 仅引用输入 JSON 中真实存在的网络名、电源轨与器件位号，严禁编造不存在的器件或引脚。\n"
            "2. 按顺序给出要点：① 断电万用表对地阻抗/短路测量顺序（逐一列出真实电源网络）；"
            "② 按键/LED/I2C/BOOT 等关键引脚上下拉与初始电平核查；"
            "③ SWD/UART/USB 等调试与供电接口接线极性核对；④ 首次限流上电推荐参数与观察点。\n"
            "3. 在开头明确附注：> 结果仅供参考，通电与打样前请人工复核。"
        )
        user_msg = "请根据以下当前工程真实供电与关键拓扑摘要生成《上电前安全核查清单》：\n" + json.dumps(
            context, ensure_ascii=False, indent=2
        )
    elif feature_id == "peripheral_driver":
        role_groups: dict[str, list[dict[str, Any]]] = {}
        total_grouped = 0
        for p in signal_pins:
            rkey = str(p.get("role") or "GPIO")
            bucket = role_groups.setdefault(rkey, [])
            if len(bucket) < 6 and total_grouped < 24:
                bucket.append(
                    {
                        "pin_num": p.get("pin_num"),
                        "net": p.get("net"),
                        "software_gpio": p.get("software_gpio"),
                        "polarity": p.get("polarity_summary"),
                        "active_polarity": p["active_polarity"],
                        "exclude_from_bringup": p["exclude_from_bringup"],
                        "user_confirmed": p["user_confirmed"],
                        "peers": p.get("peers")[:2] if p.get("peers") else [],
                    }
                )
                total_grouped += 1

        dedicated_non_gpio_pins = [
            p.get("net")
            for p in signal_pins
            if p.get("software_gpio") is False and p.get("net")
        ]

        macro_lines = [
            ln.strip()
            for ln in (board_pins_h or "").splitlines()
            if ln.strip().startswith("#define PIN_") and "_NUM " in ln
        ][:48]

        context = {
            "project_name": analysis.get("project_name"),
            "mcu": mcu_brief,
            "dedicated_non_gpio_pins": dedicated_non_gpio_pins,
            "peripherals_summary": role_groups,
        }
        system_msg = (
            "你是资深嵌入式固件工程师。请严格依据提供的真实 `board_pins.h` 宏名与外设分组摘要，"
            "输出精准且直给精炼、严格 ANSI C 兼容的《外设驱动模板》（`.c` 文件内容）。\n"
            "硬性约束：\n"
            "1. **准确性第一**：开头必须 `#include \"board_pins.h\"`，必须覆盖识别到的每组真实外设接口，严禁重定义、修改或编造不存在的引脚号、网络名或宏名。\n"
            "2. **专用硬件脚零 GPIO 操作红线**：严禁对所有 `software_gpio: false` 的专用硬件脚（包括但不限于 `BOOT0`、`NRST`、`OSC_IN/OSC_OUT`、`SWDIO/SWCLK`、`USB_DM/USB_DP`）生成任何 GPIO 初始化、模式配置、读取或写入代码（如 `hal_pin_mode`、`pb_hal_boot_read` 等）；若需提及启动模式或硬件配置脚，仅允许以只读注释提醒人工核对硬件跳线/上下拉电阻。\n"
            "3. **精炼结构**：同类外设（如多路 LED/按键/I2C 总线）务必参数化复用同一函数，去掉冗余示例和无关长注释。\n"
            "4. 使用 `#ifndef PINBRIDGE_HAL_PROVIDED` 保留可移植底层 HAL 桩函数；所有局部变量放在代码块最开头，确保单文件可通过 ANSI C / SDCC 语法检查。\n"
            "5. 不要手写来源署名注释（系统会自动在文件首部注入含模型名的标准来源声明），直接从 #include \"board_pins.h\" 或文件说明注释开始。\n"
            "6. 只输出单个 ```c 代码块，不要附加额外长篇解释。"
        )
        user_msg = (
            "当前工程 `board_pins.h` 已核验信号脚宏定义（须严格对齐）：\n```c\n"
            + "\n".join(macro_lines)
            + "\n```\n\n外设角色分组摘要（`peripherals_summary`）：\n"
            + json.dumps(context, ensure_ascii=False, indent=2)
        )
    else:  # bom_optimize
        grouped_map: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for c in comps_raw:
            cname = str(c.get("name") or "")
            cfp = str(c.get("footprint") or "")
            clcsc = str(c.get("lcsc_id") or "")
            ccls = str(c.get("part_class") or "")
            gkey = (cname, cfp, clcsc, ccls)
            entry = grouped_map.get(gkey)
            if entry is None:
                entry = {
                    "name": cname,
                    "footprint": cfp,
                    "lcsc_id": clcsc,
                    "part_class": ccls,
                    "qty": 0,
                    "designators": [],
                }
                grouped_map[gkey] = entry
            entry["qty"] += 1
            des = str(c.get("designator") or "").strip()
            if des and len(entry["designators"]) < 12:
                entry["designators"].append(des)
        bom_groups = sorted(
            grouped_map.values(),
            key=lambda x: (-int(x.get("qty") or 0), str(x.get("part_class") or ""), str(x.get("name") or "")),
        )[:80]
        context = {
            "project_name": analysis.get("project_name"),
            "component_count": analysis.get("component_count", 0),
            "mcu": mcu_brief,
            "part_class_summary": diag.get("part_class_summary") or {},
            "issues": [
                it for it in (diag.get("issues") or [])
                if it.get("code") in {"MISSING_FOOTPRINT", "MISSING_LCSC_ID", "DUPLICATE_DESIGNATOR"}
            ],
            "bom_groups": bom_groups,
        }
        system_msg = (
            "你是嘉立创 SMT 物料与成本优化顾问。请严格依据提供的聚合 BOM 分组清单（`bom_groups`）与立创库分类统计，"
            "输出精准且直给精炼的中文 Markdown《BOM 优化与替代建议》（以简洁表格和核查要点为主，去掉冗余套话，但**准确性第一，严禁遗漏关键缺失或误判核心 IC**）。\n"
            "硬性约束：\n"
            "1. 仅分析输入 JSON 中真实存在的器件位号、型号、封装、立创 C 码与 Basic/Extended 分类，严禁虚构不存在的物料或编造具体实时库存价格。\n"
            "2. 重点排查：① `Extended Part` 扩展库器件中可替换为 `Basic Part` 基础库的阻容/二极管/常用三极管；"
            "② 阻容规格（如封装、阻值、容值）合并归类减少换料费的方案；"
            "③ 缺封装或缺 C 码器件的补全提醒与常用通用替代方向（注明需人工在立创商城核对封装与耐压）。\n"
            "3. 在开头明确附注：> 结果仅供参考，通电与打样前请人工复核。"
        )
        user_msg = "请根据以下当前工程聚合 BOM 分组与立创库分类统计生成《BOM 优化与替代建议》：\n" + json.dumps(
            context, ensure_ascii=False, indent=2
        )

    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def enhance_with_verification_loop(
    analysis: dict[str, Any],
    client_fn: Callable[[list[dict[str, str]]], dict[str, Any]],
    max_retries: int = 1,
) -> dict[str, Any]:
    """调用大模型生成头文件并执行引脚网表一致性校验，未通过时回传报错自动重试自修复并产出完整轨迹。"""
    mcu = analysis.get("mcu") or {}
    messages = build_compact_topology_prompt(analysis)
    initial_messages = [dict(m) for m in messages]
    signal_pin_count = sum(1 for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER")
    prompt_chars = sum(len(m.get("content", "")) for m in initial_messages)

    attempts: list[dict[str, Any]] = []
    trace_rounds: list[dict[str, Any]] = []
    runtime_secrets = _runtime_secrets()
    header_code = ""

    for attempt_idx in range(1, max_retries + 2):
        resp = client_fn(messages)
        raw_content = str(resp.get("content") or "")
        header_code = _extract_code_block(raw_content)
        verify_res = verify_generated_header(header_code, analysis.get("mcu"))

        attempt_record = {
            "attempt": attempt_idx,
            "model": resp.get("model"),
            "latency_ms": resp.get("latency_ms"),
            "usage": resp.get("usage", {}),
            "verification": verify_res,
        }
        attempts.append(attempt_record)

        feedback_sent: str | None = None
        if not verify_res["ok"] and attempt_idx <= max_retries:
            err_summary = "\n".join(f"- {e}" for e in verify_res["errors"])
            feedback_sent = (
                "引脚与网表一致性校验未通过，请严格修正以下错误并重新输出完整 ```c 代码块：\n"
                f"{err_summary}"
            )

        trace_rounds.append(
            {
                "attempt": attempt_idx,
                "model": resp.get("model"),
                "latency_ms": resp.get("latency_ms"),
                "usage": resp.get("usage", {}),
                "raw_output_preview": sanitize_secrets_in_obj(raw_content, runtime_secrets)[:2000],
                "preview_truncated": len(raw_content) > 2000,
                "extracted_header_sha256": hashlib.sha256(header_code.encode("utf-8")).hexdigest(),
                "extracted_header_code": sanitize_secrets_in_obj(header_code, runtime_secrets),
                "extracted_header_lines": len(header_code.splitlines()) if header_code else 0,
                "verification": verify_res,
                "feedback_sent": feedback_sent,
            }
        )

        if verify_res["ok"]:
            trace = {
                "project_name": analysis.get("project_name"),
                "mcu_designator": mcu.get("designator"),
                "signal_pin_count": signal_pin_count,
                "prompt_chars": prompt_chars,
                "initial_messages": initial_messages,
                "rounds": trace_rounds,
                "final_ok": True,
                "repaired_on_retry": attempt_idx > 1,
            }
            return {
                "ok": True,
                "attempts_used": attempt_idx,
                "header_code": header_code,
                "verification": verify_res,
                "attempts": attempts,
                "trace": trace,
            }

        if feedback_sent is not None:
            messages = [
                *messages,
                {"role": "assistant", "content": raw_content},
                {"role": "user", "content": feedback_sent},
            ]

    last_ver = attempts[-1]["verification"] if attempts else {"ok": False, "errors": []}
    trace = {
        "project_name": analysis.get("project_name"),
        "mcu_designator": mcu.get("designator"),
        "signal_pin_count": signal_pin_count,
        "prompt_chars": prompt_chars,
        "initial_messages": initial_messages,
        "rounds": trace_rounds,
        "final_ok": False,
        "repaired_on_retry": False,
    }
    return {
        "ok": False,
        "attempts_used": len(attempts),
        "header_code": header_code if attempts else "",
        "verification": last_ver,
        "attempts": attempts,
        "trace": trace,
    }


def make_openai_client(
    provider_id: str,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    proxy_url: str | None = None,
    protocol: str | None = None,
    retry_policy: str = "default",
    timeout_sec: int = 120,
    stream: bool = True,
    max_total_sec: float | None = None,
    max_tokens: int | None = None,
) -> Callable[[list[dict[str, str]]], dict[str, Any]]:
    """根据预设厂商或自定义端点构建 client_fn，默认从环境变量读取 API Key。"""
    preset = PROVIDER_PRESETS.get(provider_id, {})
    resolved_url = base_url or str(preset.get("base_url") or "")
    resolved_model = model or str(preset.get("default_model") or "")
    env_name = str(preset.get("env_key") or "OPENAI_API_KEY")
    resolved_key = api_key or os.environ.get(env_name, "")
    if not resolved_url or not resolved_model:
        raise LlmClientError(f"缺少厂商 {provider_id} 的 base_url 或 model 配置")
    if not resolved_key:
        raise LlmClientError(f"未检测到环境变量 {env_name}，请先配置 API Key")

    mismatch = check_subscription_endpoint_mismatch(
        resolved_key,
        resolved_url,
        provider_id=provider_id,
        protocol=protocol,
    )
    if mismatch.get("mismatch"):
        raise LlmClientError(
            f"{mismatch['reason']} 请改用订阅专属端点: {mismatch['recommended_base_url']}"
        )

    return lambda msgs: chat_completion(
        base_url=resolved_url,
        api_key=resolved_key,
        model=resolved_model,
        messages=msgs,
        timeout_sec=timeout_sec,
        proxy_url=proxy_url,
        protocol=protocol,
        stream=stream,
        retry_policy=retry_policy,
        max_total_sec=max_total_sec,
        max_tokens=max_tokens,
    )
