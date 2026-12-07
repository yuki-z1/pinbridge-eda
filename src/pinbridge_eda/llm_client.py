"""零第三方依赖 OpenAI 兼容多厂商模型客户端与带门禁自修复评测闭环。"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from pinbridge_eda.verifier import verify_generated_header

_CODE_FENCE_RE = re.compile(r"```(?:c|h|cpp)?\s*\n([\s\S]*?)```", re.IGNORECASE)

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
        "default_model": "qwen-max",
        "tier": "flagship",
        "subscription_endpoints": SUBSCRIPTION_ENDPOINTS["aliyun_qwen"],
    },
    "moonshot_kimi": {
        "vendor": "月之暗面（Kimi）",
        "base_url": "https://api.moonshot.cn/v1",
        "env_key": "MOONSHOT_API_KEY",
        "default_model": "moonshot-v1-32k",
        "tier": "flagship",
    },
    "deepseek": {
        "vendor": "DeepSeek（深度求索）",
        "base_url": "https://api.deepseek.com/v1",
        "env_key": "DEEPSEEK_API_KEY",
        "default_model": "deepseek-chat",
        "tier": "economy",
    },
    "zhipu_glm": {
        "vendor": "智谱AI（GLM）",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "env_key": "ZHIPU_API_KEY",
        "default_model": "glm-4-plus",
        "tier": "economy",
    },
    "bytedance_doubao": {
        "vendor": "字节跳动（豆包）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "env_key": "ARK_API_KEY",
        "default_model": "doubao-pro-32k",
        "tier": "flagship",
        "subscription_endpoints": SUBSCRIPTION_ENDPOINTS["bytedance_doubao"],
    },
    "stepfun": {
        "vendor": "阶跃星辰（StepFun）",
        "base_url": "https://api.stepfun.com/v1",
        "env_key": "STEPFUN_API_KEY",
        "default_model": "step-2-16k",
        "tier": "economy",
    },
    "tencent_hunyuan": {
        "vendor": "腾讯（混元）",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "env_key": "HUNYUAN_API_KEY",
        "default_model": "hunyuan-turbos-latest",
        "tier": "economy",
    },
    "xiaomi_mimo": {
        "vendor": "小米（MiMo）",
        "base_url": "https://api.xiaomimimo.com/v1",
        "env_key": "XIAOMI_MIMO_API_KEY",
        "default_model": "mimo-v2",
        "tier": "economy",
    },
    "google_gemini": {
        "vendor": "Google（Gemini）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "env_key": "GEMINI_API_KEY",
        "default_model": "gemini-2.5-pro",
        "tier": "flagship",
    },
    "anthropic_claude": {
        "vendor": "Anthropic（Claude）",
        "base_url": "https://api.anthropic.com/v1",
        "env_key": "ANTHROPIC_API_KEY",
        "default_model": "claude-sonnet-4-5",
        "tier": "flagship",
    },
    "minimax": {
        "vendor": "MiniMax（稀宇科技）",
        "base_url": "https://api.minimaxi.com/v1",
        "env_key": "MINIMAX_API_KEY",
        "default_model": "MiniMax-M4",
        "tier": "flagship",
    },
}


class LlmClientError(RuntimeError):
    """大模型 HTTP 请求或响应解析异常。"""


def is_subscription_endpoint(base_url: str) -> bool:
    """判断给定 Base URL 是否为官方 Coding Plan / Token Plan 订阅专属端点。"""
    parsed = urllib.parse.urlparse(base_url.strip())
    host = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/").lower()
    if any(tag in host for tag in ("coding.dashscope", "coding-intl.dashscope", "token-plan")):
        return True
    if any(seg in path for seg in ("/apps/anthropic", "/api/coding", "/token-plan", "/coding/v")):
        return True
    return False


def check_subscription_endpoint_mismatch(
    api_key: str,
    base_url: str,
    provider_id: str | None = None,
    protocol: str | None = None,
) -> dict[str, Any]:
    """检测订阅套餐密钥（如 sk-sp-）是否误指向了普通按量付费端点。"""
    key_clean = (api_key or "").strip()
    url_clean = (base_url or "").strip()
    is_sub_key = key_clean.startswith("sk-sp-")
    is_sub_url = is_subscription_endpoint(url_clean) if url_clean else False

    if is_sub_key and not is_sub_url:
        parsed = urllib.parse.urlparse(url_clean)
        host = (parsed.hostname or "").lower()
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
    parsed = urllib.parse.urlparse(base_url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/").lower()
    if host == "api.anthropic.com" and "/openai" not in path and "/chat/completions" not in path:
        return True
    if "/apps/anthropic" in path:
        return True
    if host.endswith("volces.com") and path.endswith("/api/coding"):
        return True
    return False


def chat_completion(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    timeout_sec: int = 60,
    temperature: float = 0.1,
    proxy_url: str | None = None,
    protocol: str | None = None,
) -> dict[str, Any]:
    """使用标准库 urllib 调用 OpenAI 兼容或原生 Anthropic Messages 接口。"""
    mismatch = check_subscription_endpoint_mismatch(api_key, base_url, protocol=protocol)
    if mismatch.get("mismatch"):
        raise LlmClientError(
            f"{mismatch['reason']} 请改用订阅专属端点: {mismatch['recommended_base_url']}"
        )

    is_anthropic = _is_native_anthropic_endpoint(base_url, protocol=protocol)
    endpoint = base_url.rstrip("/")

    if is_anthropic:
        if not endpoint.endswith("/messages"):
            endpoint = f"{endpoint}/messages"
        system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        chat_messages = [
            {"role": m.get("role", "user"), "content": m.get("content", "")}
            for m in messages
            if m.get("role") != "system"
        ]
        body_dict: dict[str, Any] = {
            "model": model,
            "max_tokens": 4096,
            "temperature": temperature,
            "messages": chat_messages,
        }
        if system_parts:
            body_dict["system"] = "\n\n".join(system_parts)
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
    else:
        if not endpoint.endswith("/chat/completions"):
            endpoint = f"{endpoint}/chat/completions"
        body_dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }

    payload = json.dumps(body_dict, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(endpoint, data=payload, method="POST", headers=headers)

    handlers: list[Any] = []
    if proxy_url:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    opener = urllib.request.build_opener(*handlers)

    started = time.perf_counter()
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            body_text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise LlmClientError(f"HTTP {exc.code} 请求失败: {err_body[:300]}") from exc
    except urllib.error.URLError as exc:
        raise LlmClientError(f"网络连接失败: {exc.reason}") from exc

    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    try:
        data = json.loads(body_text)
    except json.JSONDecodeError as exc:
        raise LlmClientError(f"响应非有效 JSON: {exc.msg}") from exc

    content = ""
    if is_anthropic:
        blocks = data.get("content") or []
        content = "".join(
            str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
    else:
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            content = str((choices[0].get("message") or {}).get("content") or "")

    return {
        "content": content,
        "model": data.get("model", model),
        "usage": data.get("usage", {}),
        "latency_ms": latency_ms,
    }


def build_compact_topology_prompt(analysis: dict[str, Any]) -> list[dict[str, str]]:
    """将全板网表拓扑与体检压缩为低 Token 提示词，约束模型严禁编造引脚。"""
    mcu = analysis.get("mcu") or {}
    signal_pins = [
        {
            "pin_num": p["pin_num"],
            "pin_name": p["pin_name"],
            "net": p["net"],
            "role": p["role"],
            "peers": [f"{x['designator']}({x['name']})" for x in (p.get("peers") or [])[:3]],
        }
        for p in (mcu.get("pins") or [])
        if p.get("net") is not None and p.get("role") != "POWER"
    ]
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
        "2. 每个已连信号引脚必须生成 `#define PIN_<NET>_NUM <pin> /* @pinbridge pin=<pin_num> net=<net> */`。\n"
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
    match = _CODE_FENCE_RE.search(text)
    return match.group(1).strip() if match else text.strip()


ADVANCED_FEATURES: dict[str, dict[str, str]] = {
    "power_safety": {
        "title": "上电前安全核查",
        "filename": "power_safety_checklist.md",
        "content_type": "markdown",
        "desc": "通电前电源对地短路测量顺序、上下拉状态与调试口接线核对",
    },
    "peripheral_driver": {
        "title": "外设驱动模板",
        "filename": "peripheral_drivers_template.c",
        "content_type": "c",
        "desc": "基于识别出的传感器与总线，生成可直接补全业务的初始化驱动模板",
    },
    "bom_optimize": {
        "title": "BOM 优化与替代建议",
        "filename": "bom_optimization.md",
        "content_type": "markdown",
        "desc": "排查立创扩展库阻容合并方案与常用器件替代型号",
    },
}


def build_advanced_feature_prompt(
    feature_id: str,
    analysis: dict[str, Any],
    board_pins_h: str = "",
) -> list[dict[str, str]]:
    """基于工程真实拓扑/网表/器件摘要构造 3 项高级功能提示词，严禁脱离网表编造。"""
    if feature_id not in ADVANCED_FEATURES:
        raise ValueError(f"不支持的高级功能类型: {feature_id}")

    mcu = analysis.get("mcu") or {}
    signal_pins = [
        {
            "pin_num": p.get("pin_num"),
            "pin_name": p.get("pin_name"),
            "net": p.get("net"),
            "role": p.get("role"),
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
    ][:24]

    comps_raw = (analysis.get("layout_preview") or {}).get("components") or []
    bom_items = [
        {
            "designator": c.get("designator"),
            "name": c.get("name"),
            "footprint": c.get("footprint"),
            "lcsc_id": c.get("lcsc_id"),
            "part_class": c.get("part_class"),
        }
        for c in comps_raw[:120]
    ]

    diag = analysis.get("diagnostics") or {}
    context = {
        "project_name": analysis.get("project_name"),
        "component_count": analysis.get("component_count", 0),
        "net_count": analysis.get("net_count", 0),
        "mcu": {
            "designator": mcu.get("designator"),
            "name": mcu.get("name"),
            "footprint": mcu.get("footprint"),
            "lcsc_id": mcu.get("lcsc_id"),
        }
        if mcu
        else None,
        "signal_pins": signal_pins,
        "power_pins": power_pins,
        "part_class_summary": diag.get("part_class_summary") or {},
        "issues": diag.get("issues") or [],
        "bom_items": bom_items,
    }

    if feature_id == "power_safety":
        system_msg = (
            "你是资深硬件调试工程师。请严格依据提供的真实原理图拓扑、供电引脚、极性摘要与 BOM 信息，"
            "输出中文 Markdown 格式《上电前安全核查清单》。\n"
            "硬性约束：\n"
            "1. 仅引用输入 JSON 中真实存在的网络名、电源轨与器件位号，严禁编造不存在的器件或引脚。\n"
            "2. 按顺序给出：① 断电万用表对地阻抗/短路测量顺序（逐一列出真实电源网络）；"
            "② 按键/LED/I2C/BOOT 等关键引脚上下拉与初始电平核查；"
            "③ SWD/UART/USB 等调试与供电接口接线极性核对；④ 首次限流上电推荐参数与观察点。\n"
            "3. 在开头明确附注：> 结果仅供参考，通电与打样前请人工复核。"
        )
        user_msg = "请根据以下当前工程真实网表摘要生成《上电前安全核查清单》：\n" + json.dumps(
            context, ensure_ascii=False, indent=2
        )
    elif feature_id == "peripheral_driver":
        system_msg = (
            "你是资深嵌入式固件工程师。请严格依据提供的真实 `board_pins.h` 与主控引脚拓扑 JSON，"
            "输出严格 ANSI C 兼容的《外设驱动模板》（`.c` 文件内容）。\n"
            "硬性约束：\n"
            "1. 开头必须 `#include \"board_pins.h\"`，且严禁重定义、修改或编造 `board_pins.h` 中不存在的引脚号、网络名或宏名。\n"
            "2. 根据实际识别出的外设（如 I2C 传感器、SPI Flash、OLED、LED、按键、UART 等），生成可直接补全业务逻辑的模块化初始化与读写驱动模板，并在注释中说明极性与上下拉要求。\n"
            "3. 使用 `#ifndef PINBRIDGE_HAL_PROVIDED` 保留可移植底层 HAL 桩函数；所有局部变量放在代码块最开头，确保单文件可通过 ANSI C / SDCC 语法检查。\n"
            "4. 在文件头部注释标明：`/* 结果仅供参考，通电与打样前请人工复核 */`。\n"
            "5. 将完整 C 代码放在单个 ```c 代码块内输出。"
        )
        user_msg = (
            "当前工程真实 `board_pins.h` 内容如下（必须严格对齐其中宏名与引脚）：\n```c\n"
            + board_pins_h
            + "\n```\n\n当前工程真实外设拓扑与极性摘要：\n"
            + json.dumps(context, ensure_ascii=False, indent=2)
        )
    else:  # bom_optimize
        system_msg = (
            "你是嘉立创 SMT 物料与成本优化顾问。请严格依据提供的真实 BOM 器件清单与立创库分类统计，"
            "输出中文 Markdown 格式《BOM 优化与替代建议》。\n"
            "硬性约束：\n"
            "1. 仅分析输入 JSON 中真实存在的器件位号、型号、封装、立创 C 码与 Basic/Extended 分类，严禁虚构不存在的物料或编造具体实时库存价格。\n"
            "2. 重点排查：① `Extended Part` 扩展库器件中可替换为 `Basic Part` 基础库的阻容/二极管/常用三极管；"
            "② 阻容规格（如封装、阻值、容值）合并归类减少换料费的方案；"
            "③ 缺封装或缺 C 码器件的补全提醒与常用通用替代方向（注明需人工在立创商城核对封装与耐压）。\n"
            "3. 在开头明确附注：> 结果仅供参考，通电与打样前请人工复核。"
        )
        user_msg = "请根据以下当前工程真实 BOM 与立创库分类统计生成《BOM 优化与替代建议》：\n" + json.dumps(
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
    """调用大模型生成头文件并执行零幻觉校验，未通过时回传报错自动重试自修复并产出完整轨迹。"""
    mcu = analysis.get("mcu") or {}
    messages = build_compact_topology_prompt(analysis)
    initial_messages = [dict(m) for m in messages]
    signal_pin_count = sum(1 for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER")
    prompt_chars = sum(len(m.get("content", "")) for m in initial_messages)

    attempts: list[dict[str, Any]] = []
    trace_rounds: list[dict[str, Any]] = []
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
                "零幻觉网表一致性校验未通过，请严格修正以下错误并重新输出完整 ```c 代码块：\n"
                f"{err_summary}"
            )

        trace_rounds.append(
            {
                "attempt": attempt_idx,
                "model": resp.get("model"),
                "latency_ms": resp.get("latency_ms"),
                "usage": resp.get("usage", {}),
                "raw_output_preview": raw_content[:2000],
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
        proxy_url=proxy_url,
        protocol=protocol,
    )
