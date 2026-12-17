"""PinBridge-EDA 多厂商全球大模型分层跑分与可追溯审计脚本。

重点验证：
1. 本地拓扑剪枝使原始 .esch2 体积压缩 80%+，极大降低推理 Token 消耗；
2. 「旗舰模型 vs 平价/轻量国产模型」在同一套真实 .eprj3 工程上的首轮通过率、
   网表一致性门禁自修复后通过率与本机 C 编译器（sdcc/gcc/clang）编译通过率；
3. 自动落盘脱敏的 traces/<id>_trace.json，证明大模型推理 + 确定性裁判闭环的可追溯价值。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from pinbridge_eda.diff_engine import diff_projects  # noqa: E402
from pinbridge_eda.firmware_gen import generate_firmware_bundle, render_bringup_test_c  # noqa: E402
from pinbridge_eda.llm_client import (  # noqa: E402
    build_compact_topology_prompt,
    check_benchmark_eligibility,
    enhance_with_verification_loop,
    make_openai_client,
    sanitize_secrets_in_obj,
)
from pinbridge_eda.topology_engine import analyze_project  # noqa: E402
from pinbridge_eda.verifier import check_c_syntax  # noqa: E402

_WIN_ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'`<>|;,]+")
_UNIX_USER_PATH_RE = re.compile(r"/(?:Users|home|tmp|var/folders)/[^\s\"'`<>|;,]+")


def _sanitize_text_paths(text: str, extra_roots: list[Path] | None = None) -> str:
    """脱敏文本中的临时目录、工程目录与盘符/用户目录绝对路径。"""
    cleaned = str(text or "")
    if not cleaned:
        return cleaned

    replacements: list[tuple[str, str]] = []
    temp_root = Path(tempfile.gettempdir()).resolve()
    replacements.append((str(temp_root), "<tmp>"))
    replacements.append((temp_root.as_posix(), "<tmp>"))
    replacements.append((str(_REPO_ROOT.resolve()), "<repo>"))
    replacements.append((_REPO_ROOT.resolve().as_posix(), "<repo>"))

    for root in extra_roots or []:
        try:
            resolved = root.resolve()
        except OSError:
            resolved = root
        tag = "<tmp>" if "tmp" in str(resolved).lower() or "temp" in str(resolved).lower() else "<project>"
        replacements.append((str(resolved), tag))
        replacements.append((resolved.as_posix(), tag))
        replacements.append((str(root), tag))
        replacements.append((root.as_posix(), tag))

    # 优先替换更长前缀，防止子串残留
    for raw_prefix, tag in sorted(replacements, key=lambda x: len(x[0]), reverse=True):
        if raw_prefix:
            cleaned = cleaned.replace(raw_prefix, tag)

    def _replace_abs(match: re.Match[str]) -> str:
        raw_val = match.group(0)
        suffix = ""
        while raw_val and raw_val[-1] in ".,:;)]}":
            suffix = raw_val[-1] + suffix
            raw_val = raw_val[:-1]
        norm = raw_val.replace("\\", "/").rstrip("/")
        base = norm.rsplit("/", 1)[-1] if "/" in norm else norm
        lower_norm = norm.lower()
        prefix = "<tmp>" if ("/temp/" in lower_norm or "/tmp/" in lower_norm or lower_norm.endswith("/temp")) else "<path>"
        if base:
            return f"{prefix}/{base}{suffix}"
        return f"{prefix}{suffix}"

    cleaned = _WIN_ABS_PATH_RE.sub(_replace_abs, cleaned)
    cleaned = _UNIX_USER_PATH_RE.sub(_replace_abs, cleaned)
    return cleaned


def _sanitize_obj_paths(
    obj: Any,
    extra_roots: list[Path] | None = None,
    secrets: list[str] | None = None,
) -> Any:
    """递归脱敏字典与列表中的所有字符串绝对路径与潜在敏感凭据。"""
    if isinstance(obj, str):
        return sanitize_secrets_in_obj(_sanitize_text_paths(obj, extra_roots=extra_roots), secrets or ())
    if isinstance(obj, list):
        return [_sanitize_obj_paths(item, extra_roots=extra_roots, secrets=secrets) for item in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_obj_paths(v, extra_roots=extra_roots, secrets=secrets) for k, v in obj.items()}
    return obj


def _atomic_write_text(path: Path, text: str) -> None:
    """同目录临时文件原子落盘，并在 Windows 瞬时句柄占用时短暂退避重试。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            delete=False,
        ) as stream:
            tmp = stream.name
            stream.write(text)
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


def _compute_project_fingerprint(
    analysis: dict[str, Any],
    target_project: str,
    raw_esch_chars: int,
) -> str:
    """计算评测工程的确定性内容指纹，防止 --merge 跨工程混并成绩。"""
    mcu = analysis.get("mcu") or {}
    pins_sig = [
        [str(p.get("pin_num") or ""), str(p.get("net") or ""), str(p.get("role") or "")]
        for p in (mcu.get("pins") or [])
    ]
    payload = {
        "target_project": target_project,
        "raw_esch_chars": int(raw_esch_chars or 0),
        "component_count": int(analysis.get("component_count") or 0),
        "net_count": int(analysis.get("net_count") or 0),
        "mcu": [str(mcu.get("designator") or ""), str(mcu.get("name") or "")],
        "pins": pins_sig,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _measure_raw_esch_chars(project_path: Path) -> int:
    search_dir = project_path.parent if project_path.is_file() else project_path
    total = 0
    for fpath in search_dir.rglob("*.esch2"):
        total += len(fpath.read_text(encoding="utf-8", errors="replace"))
    return total


def _extract_total_tokens(rounds: list[dict[str, Any]]) -> int:
    total = 0
    for r in rounds:
        usage = r.get("usage") or {}
        if isinstance(usage, dict):
            if usage.get("total_tokens") is not None:
                total += int(usage.get("total_tokens") or 0)
            elif "input_tokens" in usage or "output_tokens" in usage:
                total += int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
            else:
                total += int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
    return total


def _resolve_entry_proxy(entry: dict[str, Any], global_proxy: str | None) -> str | None:
    """解析单条模型配置的代理策略：空字符串代表强制直连，非空代表显式代理，None 为默认。"""
    explicit = entry.get("proxy")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    use_proxy = entry.get("use_proxy")
    if use_proxy is False:
        return ""
    if use_proxy is True:
        if global_proxy and global_proxy.strip():
            return global_proxy.strip()
        env_proxy = (
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("HTTP_PROXY")
            or os.environ.get("http_proxy")
        )
        return env_proxy.strip() if isinstance(env_proxy, str) and env_proxy.strip() else None

    if global_proxy and global_proxy.strip():
        return global_proxy.strip()
    return None


def _proxy_mode_label(effective_proxy: str | None) -> str:
    if effective_proxy == "":
        return "direct"
    if isinstance(effective_proxy, str) and effective_proxy.strip():
        return "proxy"
    return "default"


def _resolve_entry_env_key(entry: dict[str, Any], api_key_env_override: str | None) -> str:
    if api_key_env_override and api_key_env_override.strip():
        return api_key_env_override.strip()
    return str(entry.get("api_key_env") or entry.get("env_key") or "OPENAI_API_KEY")


def _compute_aggregates(models: list[dict[str, Any]]) -> dict[str, Any]:
    tier_summary: dict[str, dict[str, int]] = {}
    evaluated_vendors: list[str] = []
    passed_vendors: list[str] = []

    for row in models:
        if row.get("status") != "evaluated":
            continue
        vendor = str(row.get("vendor") or row.get("id") or "").strip()
        if vendor and vendor not in evaluated_vendors:
            evaluated_vendors.append(vendor)
        compiled_ok = bool(row.get("c_syntax_ok") and row.get("compiler_checked"))
        if vendor and row.get("passed_final") and compiled_ok and vendor not in passed_vendors:
            passed_vendors.append(vendor)

        t = str(row.get("tier") or "economy")
        bucket = tier_summary.setdefault(
            t,
            {"evaluated": 0, "pass_at_1": 0, "passed_final": 0, "c_syntax_ok": 0, "compiled_ok": 0, "static_only": 0},
        )
        bucket["evaluated"] += 1
        bucket["pass_at_1"] += 1 if row.get("pass_at_1") else 0
        bucket["passed_final"] += 1 if row.get("passed_final") else 0
        bucket["c_syntax_ok"] += 1 if row.get("c_syntax_ok") else 0
        bucket["compiled_ok"] += 1 if compiled_ok else 0
        if row.get("c_syntax_ok") and not row.get("compiler_checked"):
            bucket["static_only"] += 1

    return {
        "tier_summary": tier_summary,
        "evaluated_vendors": evaluated_vendors,
        "evaluated_vendor_count": len(evaluated_vendors),
        "passed_vendors": passed_vendors,
        "passed_vendor_count": len(passed_vendors),
    }


def _merge_model_rows(existing_rows: list[dict[str, Any]], new_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = [dict(r) for r in existing_rows if isinstance(r, dict) and r.get("id")]
    idx_by_id: dict[str, int] = {str(r["id"]): i for i, r in enumerate(merged)}

    for row in new_rows:
        rid = str(row.get("id") or "")
        if not rid:
            continue
        if rid in idx_by_id:
            prev = merged[idx_by_id[rid]]
            if prev.get("status") == "evaluated" and row.get("status") == "skipped":
                continue
            merged[idx_by_id[rid]] = row
        else:
            idx_by_id[rid] = len(merged)
            merged.append(row)
    return merged


def run_offline_examples_baseline(examples_root: Path) -> dict[str, Any]:
    """执行 3 套公开样例的离线确定性基线验收，并测算拓扑剪枝压缩率。"""
    ex01 = examples_root / "01_normal_stm32_board"
    ex02 = examples_root / "02_faulty_diagnostics_board"
    ex03_v1 = examples_root / "03_revision_v1_v2" / "v1"
    ex03_v2 = examples_root / "03_revision_v1_v2" / "v2"

    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        res01 = generate_firmware_bundle(ex01, tmp_path / "ex01")
        raw01 = _measure_raw_esch_chars(ex01)
        prompt01_chars = sum(len(m["content"]) for m in build_compact_topology_prompt(res01["analysis"]))
        ratio01 = round((1.0 - prompt01_chars / raw01) * 100, 1) if raw01 else 0.0
        results["01_normal_stm32_board"] = {
            "ok": bool(res01["ok"]),
            "parse_warnings": len(res01["analysis"].get("parse_warnings") or []),
            "diagnostic_issues": (res01["analysis"].get("diagnostics") or {}).get("issue_count", 0),
            "signal_coverage": (res01.get("verification") or {}).get("signal_coverage", 0.0),
            "compiler": (res01.get("syntax_check") or {}).get("compiler"),
            "compiler_checked": bool((res01.get("syntax_check") or {}).get("compiler_checked")),
            "raw_esch_chars": raw01,
            "compact_prompt_chars": prompt01_chars,
            "compression_reduction_pct": ratio01,
        }

        res02 = generate_firmware_bundle(ex02, tmp_path / "ex02")
        results["02_faulty_diagnostics_board"] = {
            "ok": bool(res02.get("blocked") and not res02.get("ok")),
            "blocked": bool(res02.get("blocked")),
            "parse_warnings": len(res02["analysis"].get("parse_warnings") or []),
            "diagnostic_issues": (res02["analysis"].get("diagnostics") or {}).get("issue_count", 0),
            "blocking_reasons": res02.get("blocking_reasons") or [],
        }

    diff03 = diff_projects(ex03_v1, ex03_v2)
    results["03_revision_v1_v2"] = {
        "ok": bool(diff03.get("has_semantic_changes") and len(diff03.get("remapped_signals") or []) == 1),
        "remapped_signals": len(diff03.get("remapped_signals") or []),
        "component_changes": len(diff03.get("component_changes") or []),
        "patch_lines_added": diff03.get("patch_lines_added", 0),
        "patch_lines_removed": diff03.get("patch_lines_removed", 0),
    }
    return results


def _evaluate_single_model(
    entry: dict[str, Any],
    analysis: dict[str, Any],
    raw_esch_chars: int,
    max_retries: int,
    proxy_url: str | None,
    base_url_override: str | None,
    api_key_env_override: str | None,
    traces_dir: Path,
    client_factory: Callable[[dict[str, Any]], Callable[[list[dict[str, str]]], dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    entry_id = str(entry["id"])
    vendor = str(entry.get("vendor") or entry_id)
    platform = str(entry.get("platform") or "官方直连")
    tier = str(entry.get("tier") or "economy")
    model_name = str(entry["model"])
    env_key = _resolve_entry_env_key(entry, api_key_env_override)
    base_url = base_url_override or str(entry.get("base_url") or "")
    effective_proxy = _resolve_entry_proxy(entry, proxy_url)
    proxy_mode = _proxy_mode_label(effective_proxy)

    api_key = ""
    try:
        if client_factory is not None:
            resolved_entry = {
                **entry,
                "_resolved_proxy": effective_proxy,
                "_resolved_stream": False,
                "_resolved_base_url": base_url,
                "_resolved_env_key": env_key,
            }
            client_fn = client_factory(resolved_entry)
        else:
            api_key = os.environ.get(env_key, "").strip()
            if not api_key:
                return {
                    "id": entry_id,
                    "vendor": vendor,
                    "platform": platform,
                    "tier": tier,
                    "model": model_name,
                    "proxy_mode": proxy_mode,
                    "status": "skipped",
                    "reason": f"未设置环境变量 {env_key}",
                }
            eligible, reason = check_benchmark_eligibility(api_key, base_url)
            if not eligible:
                return {
                    "id": entry_id,
                    "vendor": vendor,
                    "platform": platform,
                    "tier": tier,
                    "model": model_name,
                    "proxy_mode": proxy_mode,
                    "status": "blocked_policy",
                    "reason": reason,
                }
            client_fn = make_openai_client(
                provider_id=str(entry.get("provider_id") or entry_id),
                api_key=api_key,
                model=model_name,
                base_url=base_url,
                proxy_url=effective_proxy,
                stream=False,
            )

        loop_res = enhance_with_verification_loop(analysis, client_fn, max_retries=max_retries)
        trace = loop_res.get("trace") or {}
        rounds = trace.get("rounds") or []
        pass_at_1 = bool(rounds and (rounds[0].get("verification") or {}).get("ok"))
        passed_final = bool(loop_res.get("ok"))
        repaired = bool(trace.get("repaired_on_retry"))

        syntax_res: dict[str, Any] = {"ok": False, "compiler": None, "compiler_checked": False, "errors": ["未通过网表门禁"]}
        if loop_res.get("header_code"):
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                h_file = tmp_path / "board_pins.h"
                c_file = tmp_path / "bringup_test.c"
                h_file.write_text(loop_res["header_code"], encoding="utf-8")
                c_file.write_text(render_bringup_test_c(analysis), encoding="utf-8")
                raw_syntax = check_c_syntax(h_file, c_file)
                syntax_res = _sanitize_obj_paths(raw_syntax, extra_roots=[tmp_path], secrets=[api_key])

        sanitized_trace = _sanitize_obj_paths(trace, secrets=[api_key])
        trace_payload = {
            "benchmark_id": entry_id,
            "vendor": vendor,
            "platform": platform,
            "tier": tier,
            "model": model_name,
            "proxy_mode": proxy_mode,
            "raw_esch_chars": raw_esch_chars,
            "trace": sanitized_trace,
            "syntax_check": syntax_res,
            "evaluated_at": datetime.now(timezone.utc).isoformat(),
        }
        traces_dir.mkdir(parents=True, exist_ok=True)
        rel_trace_file = f"traces/{entry_id}_trace.json"
        trace_path = traces_dir / f"{entry_id}_trace.json"
        _atomic_write_text(trace_path, json.dumps(trace_payload, ensure_ascii=False, indent=2))

        latency_total = round(sum(float(r.get("latency_ms") or 0.0) for r in rounds), 1)
        prompt_chars = int(trace.get("prompt_chars") or 0)
        reduction_pct = round((1.0 - prompt_chars / raw_esch_chars) * 100, 1) if raw_esch_chars else 0.0

        return {
            "id": entry_id,
            "vendor": vendor,
            "platform": platform,
            "tier": tier,
            "model": model_name,
            "proxy_mode": proxy_mode,
            "status": "evaluated",
            "pass_at_1": pass_at_1,
            "passed_final": passed_final,
            "repaired_on_retry": repaired,
            "attempts_used": loop_res.get("attempts_used", 0),
            "signal_coverage": (loop_res.get("verification") or {}).get("signal_coverage", 0.0),
            "c_syntax_ok": bool(syntax_res.get("ok")),
            "compiler": syntax_res.get("compiler"),
            "compiler_checked": bool(syntax_res.get("compiler_checked")),
            "latency_ms": latency_total,
            "total_tokens": _extract_total_tokens(rounds),
            "prompt_chars": prompt_chars,
            "compression_reduction_pct": reduction_pct,
            "trace_file": rel_trace_file,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "id": entry_id,
            "vendor": vendor,
            "platform": platform,
            "tier": tier,
            "model": model_name,
            "proxy_mode": proxy_mode,
            "status": "error",
            "error": str(sanitize_secrets_in_obj(_sanitize_text_paths(str(exc)), [api_key])),
        }


def render_benchmark_markdown(summary: dict[str, Any]) -> str:
    baseline = summary.get("baseline") or {}
    b01 = baseline.get("01_normal_stm32_board") or {}
    target_project = summary.get("target_project") or "NormalStm32Board"
    passed_vendors = summary.get("passed_vendors") or []
    passed_vendor_count = int(summary.get("passed_vendor_count") or len(passed_vendors))

    lines = [
        "# PinBridge-EDA 多厂商全球大模型横向评测报告",
        "",
        f"> 生成时间（UTC）：{summary.get('generated_at')} ｜ 模式：`{'dry-run（离线基线）' if summary.get('dry_run') else 'live（真实模型推理）'}` ｜ 评测工程：`{target_project}`",
        "> 合规说明：本跑分脚本仅支持标准按量 API Key，系统会自动拦截 Token Plan / Coding Plan（含 `sk-sp-` 密钥与订阅专属端点），严禁将个人编程订阅用于自动化批量压测。",
        "",
        "## 1. 公开测试样例基线与本地拓扑压缩率",
        "",
        f"- **原始原理图 `.esch2` 字符数（`01_normal_stm32_board`）**：`{b01.get('raw_esch_chars', 0)}` chars",
        f"- **本地剪枝后发送给大模型的紧凑拓扑 Prompt**：`{b01.get('compact_prompt_chars', 0)}` chars（体积直降 **`{b01.get('compression_reduction_pct', 0.0)}%`**）",
        f"- **样例一（正常 STM32 板）**：`{'PASS' if b01.get('ok') else 'FAIL'}`（信号覆盖 `{b01.get('signal_coverage', 0.0) * 100:.1f}%`, compiler=`{b01.get('compiler') or 'static'}`）",
        f"- **样例二（异常故障板阻断）**：`{'PASS' if (baseline.get('02_faulty_diagnostics_board') or {}).get('ok') else 'FAIL'}`",
        f"- **样例三（V1→V2 噪音过滤 Diff）**：`{'PASS' if (baseline.get('03_revision_v1_v2') or {}).get('ok') else 'FAIL'}`",
        "",
        "## 2. 旗舰模型 vs 平价/轻量模型横向对比表",
        "",
        "| 研发厂商 | 接入渠道 | 模型 | 层级 | 状态 | 首轮通过 (Pass@1) | 门禁自修复后通过 | 信号覆盖 | C 编译核验 | 总耗时 (ms) | 总 Token |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]

    for row in summary.get("models") or []:
        platform = row.get("platform") or "官方直连"
        if row.get("status") == "evaluated":
            p1 = "✅" if row.get("pass_at_1") else "❌"
            pf = "✅" if row.get("passed_final") else "❌"
            if row.get("repaired_on_retry") and row.get("passed_final"):
                pf = "✅（自修复）"
            cov = f"{row.get('signal_coverage', 0.0) * 100:.1f}%"
            csyn = f"{'✅' if row.get('c_syntax_ok') else '❌'} ({row.get('compiler') or 'static'})"
            lat = str(row.get("latency_ms", "-"))
            tok = str(row.get("total_tokens", "-"))
            st = "已实测"
        else:
            p1 = pf = cov = csyn = lat = tok = "-"
            st = row.get("reason") or row.get("error") or row.get("status")
        lines.append(
            f"| {row.get('vendor')} | {platform} | `{row.get('model')}` | `{row.get('tier')}` | {st} | {p1} | {pf} | {cov} | {csyn} | {lat} | {tok} |"
        )

    lines.append("")
    lines.extend(["## 3. G5 多厂商通过率汇总（旗舰 vs 平价模型）", ""])
    vendor_list_str = "、".join(passed_vendors) if passed_vendors else "暂无"
    lines.append(f"- **已全量通过厂商数**：`{passed_vendor_count}` 家（G5 目标 ≥ 6 家） ｜ 通过厂商：{vendor_list_str}")

    tier_stats = summary.get("tier_summary") or {}
    if tier_stats:
        for tier_name, st in tier_stats.items():
            compiled_cnt = st.get("compiled_ok", st["c_syntax_ok"])
            static_cnt = st.get("static_only", 0)
            static_note = f"（另有静态语法通过 `{static_cnt}`）" if static_cnt else ""
            lines.append(
                f"- **`{tier_name}` 层级**：已实测 `{st['evaluated']}` 项 ｜ 首轮通过 `{st['pass_at_1']}` ｜ "
                f"门禁自修复后总通过 `{st['passed_final']}` ｜ C 编译通过 `{compiled_cnt}`{static_note}"
            )
    lines.append("")

    return "\n".join(lines)


def run_benchmark_suite(
    *,
    config_path: Path,
    examples_root: Path,
    out_dir: Path,
    project_path: Path | None = None,
    provider_filter: set[str] | None = None,
    tier_filter: set[str] | None = None,
    base_url_override: str | None = None,
    api_key_env_override: str | None = None,
    max_retries: int = 1,
    proxy_url: str | None = None,
    dry_run: bool = False,
    merge: bool = False,
    client_factory: Callable[[dict[str, Any]], Callable[[list[dict[str, str]]], dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    entries = config.get("models") or []

    baseline = run_offline_examples_baseline(examples_root)
    target_path = Path(project_path) if project_path is not None else (examples_root / "01_normal_stm32_board")
    analysis = analyze_project(target_path)
    raw_name = str(analysis.get("project_name") or (target_path.stem if target_path.is_file() else target_path.name) or "unknown_project")
    target_project = raw_name.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    raw_esch_chars = _measure_raw_esch_chars(target_path)

    selected: list[dict[str, Any]] = []
    for item in entries:
        if provider_filter and item.get("id") not in provider_filter and item.get("provider_id") not in provider_filter:
            continue
        if tier_filter and item.get("tier") not in tier_filter:
            continue
        selected.append(item)

    traces_dir = out_dir / "traces"
    model_results: list[dict[str, Any]] = []

    prev_models: list[dict[str, Any]] = []
    project_fingerprint = _compute_project_fingerprint(analysis, target_project, raw_esch_chars)
    summary_path = out_dir / "benchmark_summary.json"
    if merge and summary_path.is_file():
        try:
            prev_summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"既有 benchmark_summary.json 已损坏，拒绝在 --merge 模式下覆盖原件: {exc.msg}") from exc
        if not isinstance(prev_summary, dict):
            raise ValueError("既有 benchmark_summary.json 顶层结构异常，拒绝 --merge 覆盖")
        prev_fp = str(prev_summary.get("project_fingerprint") or "").strip()
        if prev_fp:
            if prev_fp != project_fingerprint:
                raise ValueError("拒绝合并：既有 benchmark_summary.json 属于不同评测工程，严禁跨工程混并")
        else:
            prev_proj = str(prev_summary.get("target_project") or "").strip()
            prev_chars = prev_summary.get("target_raw_esch_chars")
            if prev_chars is not None and not str(prev_chars).strip().isdecimal():
                raise ValueError("既有 benchmark_summary.json 的 target_raw_esch_chars 无效，拒绝合并")
            if (prev_proj and prev_proj != target_project) or (
                prev_chars is not None and int(prev_chars) != int(raw_esch_chars)
            ):
                raise ValueError("拒绝合并：既有 benchmark_summary.json 与当前评测工程不匹配，严禁跨工程混并")
        prev_models = prev_summary.get("models", [])
        if not isinstance(prev_models, list) or any(
            not isinstance(row, dict) or not row.get("id") for row in prev_models
        ):
            raise ValueError("既有 benchmark_summary.json 的 models 结构异常，拒绝合并")

    for entry in selected:
        if dry_run:
            env_name = _resolve_entry_env_key(entry, api_key_env_override)
            base_url = base_url_override or str(entry.get("base_url") or "")
            effective_proxy = _resolve_entry_proxy(entry, proxy_url)
            proxy_mode = _proxy_mode_label(effective_proxy)
            api_key = os.environ.get(env_name, "").strip()
            eligible, policy_reason = check_benchmark_eligibility(api_key, base_url)
            if not eligible:
                status = "blocked_policy"
                reason = policy_reason
            elif api_key:
                status = "ready"
                reason = ""
            else:
                status = f"待配置 {env_name}"
                reason = ""
            row: dict[str, Any] = {
                "id": entry["id"],
                "vendor": entry.get("vendor", entry["id"]),
                "platform": entry.get("platform") or "官方直连",
                "tier": entry.get("tier", "economy"),
                "model": entry["model"],
                "proxy_mode": proxy_mode,
                "status": status,
            }
            if reason:
                row["reason"] = reason
            model_results.append(row)
        else:
            res = _evaluate_single_model(
                entry,
                analysis=analysis,
                raw_esch_chars=raw_esch_chars,
                max_retries=max_retries,
                proxy_url=proxy_url,
                base_url_override=base_url_override,
                api_key_env_override=api_key_env_override,
                traces_dir=traces_dir,
                client_factory=client_factory,
            )
            model_results.append(res)

    if prev_models:
        model_results = _merge_model_rows(prev_models, model_results)

    aggregates = _compute_aggregates(model_results)

    summary: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "target_project": target_project,
        "target_raw_esch_chars": raw_esch_chars,
        "project_fingerprint": project_fingerprint,
        "baseline": baseline,
        **aggregates,
        "models": model_results,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "benchmark_report.md"
    sanitized_summary = _sanitize_obj_paths(summary)
    _atomic_write_text(summary_path, json.dumps(sanitized_summary, ensure_ascii=False, indent=2))
    _atomic_write_text(report_path, render_benchmark_markdown(sanitized_summary))
    sanitized_summary["files"] = {"summary": str(summary_path), "report": str(report_path)}
    return sanitized_summary


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="PinBridge-EDA 多厂商全球大模型分层跑分脚本（仅限按量 API Key，自动拦截 Token Plan / Coding Plan 订阅压测）"
    )
    parser.add_argument("--config", default=str(_REPO_ROOT / "benchmarks" / "models_matrix.example.json"), help="模型矩阵配置文件")
    parser.add_argument("--examples-root", default=str(_REPO_ROOT / "examples"), help="公开样例根目录")
    parser.add_argument("--project", help="可选目标 .eprj3 工程目录或索引路径（默认 examples/01_normal_stm32_board）")
    parser.add_argument("--out-dir", default=str(_REPO_ROOT / "benchmarks" / "results"), help="评测结果与 trace 输出目录")
    parser.add_argument("--providers", help="逗号分隔的模型 ID 或 provider_id 过滤列表")
    parser.add_argument("--tiers", help="逗号分隔的层级过滤（flagship,economy）")
    parser.add_argument("--base-url-override", help="可选统一兼容网关 Base URL（如聚合 API 网关）")
    parser.add_argument("--api-key-env-override", help="可选统一环境变量名（配合 --base-url-override 使用）")
    parser.add_argument("--max-retries", type=int, default=1, help="网表一致性门禁自修复最大重试次数")
    parser.add_argument("--proxy", help="可选 HTTP/HTTPS 代理，如 http://127.0.0.1:7897（仅对启用代理或未禁用的条目生效）")
    parser.add_argument("--merge", action="store_true", help="按模型 ID 增量合并既有 benchmark_summary.json，避免分批跑分覆写")
    parser.add_argument("--dry-run", action="store_true", help="离线基线验证 + 订阅合规预检 + 拓扑压缩率测算（不发起外部网络请求）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = parser.parse_args(argv)

    prov_filter = {x.strip() for x in (args.providers or "").split(",") if x.strip()} or None
    tier_filter = {x.strip() for x in (args.tiers or "").split(",") if x.strip()} or None

    summary = run_benchmark_suite(
        config_path=Path(args.config),
        examples_root=Path(args.examples_root),
        out_dir=Path(args.out_dir),
        project_path=Path(args.project) if args.project else None,
        provider_filter=prov_filter,
        tier_filter=tier_filter,
        base_url_override=args.base_url_override,
        api_key_env_override=args.api_key_env_override,
        max_retries=args.max_retries,
        proxy_url=args.proxy,
        dry_run=args.dry_run,
        merge=args.merge,
    )

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        b = summary["baseline"]
        b01 = b["01_normal_stm32_board"]
        print(
            f"基线验收: ex01={b01['ok']} (压缩率 {b01['compression_reduction_pct']}%, compiler={b01.get('compiler') or 'static'}) | "
            f"ex02={b['02_faulty_diagnostics_board']['ok']} | ex03={b['03_revision_v1_v2']['ok']} | "
            f"target={summary.get('target_project')} | 通过厂商={summary.get('passed_vendor_count', 0)}"
        )
        print(f"已写出报告: {summary['files']['report']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
