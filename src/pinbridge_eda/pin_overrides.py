"""工程外引脚人工确认记录（按五元组比对，改版变更自动失效重提示）。"""

from __future__ import annotations

import copy
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ALLOWED_OVERRIDE_ROLES: tuple[str, ...] = (
    "GPIO",
    "LED",
    "BUTTON",
    "I2C",
    "SPI",
    "UART",
    "PWM",
    "ADC",
    "USB",
    "CAN",
    "RESET_BOOT",
    "CLOCK",
    "SWD",
    "RF",
    "ANALOG",
    "OTHER",
)
ALLOWED_OVERRIDE_POLARITIES: tuple[str, ...] = ("ACTIVE_LOW", "ACTIVE_HIGH", "UNKNOWN")
MUX_REVIEW_ROLES: frozenset[str] = frozenset({"I2C", "SPI", "UART", "PWM", "ADC", "USB", "CAN"})
_DEDICATED_NON_GPIO_ROLES: frozenset[str] = frozenset(
    {"POWER", "RESET_BOOT", "CLOCK", "SWD", "USB", "RF", "ANALOG"}
)
_POLARITY_SUMMARY_ZH: dict[str, str] = {
    "ACTIVE_LOW": "低电平有效（人工确认）",
    "ACTIVE_HIGH": "高电平有效（人工确认）",
    "UNKNOWN": "未知（待人工确认）",
}


def normalize_project_key(project_root: str | Path) -> str:
    """生成规范化的工程存储键，确保修正记录保存在原工程目录之外。"""
    raw = str(project_root or "").strip()
    if not raw:
        return ""
    try:
        resolved = str(Path(raw).resolve())
    except OSError:
        resolved = raw
    return os.path.normcase(os.path.normpath(resolved))


def _pin_num(value: Any) -> str:
    return str(value).strip() if type(value) in (str, int) else ""


def _review_pins(analysis: dict[str, Any]) -> tuple[dict, list[dict], Counter[str]]:
    mcu = analysis.get("mcu")
    if not isinstance(mcu, dict):
        return {}, [], Counter()
    raw = mcu.get("pins")
    pins = [p for p in raw if isinstance(p, dict)] if isinstance(raw, (list, tuple)) else []
    counts = Counter(_pin_num(p.get("pin_num")) for p in pins)
    signals = [p for p in pins if p.get("net") is not None and p.get("role") != "POWER"]
    return mcu, signals, counts


def _enabled(value: Any) -> bool:
    return value is True or value == 1 or (isinstance(value, str) and value.strip().lower() in {"true", "1"})


def make_pin_five_tuple(
    mcu: dict[str, Any],
    pin: dict[str, Any],
) -> tuple[str, str, str, str, str]:
    """构建引脚确认五元组：(MCU 位号, 封装, 物理脚号, 引脚名, 网络名)。"""
    return (
        str(mcu.get("designator") or "").strip(),
        str(mcu.get("footprint") or "").strip(),
        _pin_num(pin.get("pin_num")),
        str(pin.get("pin_name") or ""),
        str(pin.get("net") or ""),
    )


def _entry_five_tuple(entry: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        str(entry.get("mcu_designator") or "").strip(),
        str(entry.get("footprint") or "").strip(),
        _pin_num(entry.get("pin_num")),
        str(entry.get("pin_name") or ""),
        str(entry.get("net") or ""),
    )


def _auto_polarity_of(pin: dict[str, Any]) -> str:
    structured = str(pin.get("active_polarity") or "").strip().upper()
    if structured in ALLOWED_OVERRIDE_POLARITIES:
        return structured
    summary = str(pin.get("polarity_summary") or "")
    has_low = ("低电平有效" in summary) or ("低有效" in summary)
    has_high = ("高电平有效" in summary) or ("高有效" in summary)
    if has_low and not has_high:
        return "ACTIVE_LOW"
    if has_high and not has_low:
        return "ACTIVE_HIGH"
    return "UNKNOWN"


def _diff_tuple_reason_zh(
    old_t: tuple[str, str, str, str, str],
    new_t: tuple[str, str, str, str, str],
) -> str:
    labels = ("主控位号", "封装", "物理脚号", "引脚名", "网络名")
    diffs: list[str] = []
    for label, old_v, new_v in zip(labels, old_t, new_t):
        if old_v != new_v:
            diffs.append(f"{label}（{old_v or '空'} → {new_v or '空'}）")
    if not diffs:
        return "关键定义已变更，请重新确认"
    return "工程改版：" + "、".join(diffs) + "已变更，旧确认已失效，请重新确认"


def sanitize_override_entries(
    analysis: dict[str, Any],
    raw_entries: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """校验前端提交的修正项并生成带五元组快照的存储记录（严禁篡改物理脚号/引脚名/网络名）。"""
    mcu, signals, counts = _review_pins(analysis)
    pins_by_num = {_pin_num(p.get("pin_num")): p for p in signals}
    clean_entries: dict[str, dict[str, Any]] = {}
    iterable_entries = raw_entries if isinstance(raw_entries, (list, tuple)) else ()
    for item in iterable_entries:
        if not isinstance(item, dict):
            continue
        pin_num = _pin_num(item.get("pin_num"))
        truth_pin = pins_by_num.get(pin_num)
        if not pin_num or counts[pin_num] != 1 or truth_pin is None:
            continue
        role_raw = str(item.get("role") or truth_pin.get("role") or "GPIO").strip().upper()
        role = role_raw if role_raw in ALLOWED_OVERRIDE_ROLES else str(truth_pin.get("role") or "GPIO")
        pol_raw = str(item.get("active_polarity") or _auto_polarity_of(truth_pin)).strip().upper()
        pol = pol_raw if pol_raw in ALLOWED_OVERRIDE_POLARITIES else _auto_polarity_of(truth_pin)
        exclude_bringup = _enabled(item.get("exclude_bringup"))
        auto_role = str(truth_pin.get("role") or "")
        auto_pol = _auto_polarity_of(truth_pin)
        # 仅保留真实修改或显式确认/排除项
        explicit_confirm = _enabled(item.get("confirmed"))
        if role == auto_role and pol == auto_pol and not exclude_bringup and not explicit_confirm:
            continue
        mcu_des, footprint, pnum, pname, net = make_pin_five_tuple(mcu, truth_pin)
        clean_entries[pnum] = {
            "mcu_designator": mcu_des,
            "footprint": footprint,
            "pin_num": pnum,
            "pin_name": pname,
            "net": net,
            "role": role,
            "active_polarity": pol,
            "exclude_bringup": exclude_bringup,
        }
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "mcu_designator": str(mcu.get("designator") or "").strip(),
        "footprint": str(mcu.get("footprint") or "").strip(),
        "entries": clean_entries,
    }


def _saved_entries_map(saved_record: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(saved_record, dict):
        return {}
    entries = saved_record.get("entries")
    if isinstance(entries, dict):
        counts = Counter(_pin_num(k) for k in entries)
        return {num: v for k, v in entries.items()
                if (num := _pin_num(k)) and counts[num] == 1 and isinstance(v, dict)}
    return {}


def build_pin_review_rows(
    analysis: dict[str, Any],
    saved_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成前端「引脚映射确认表」行数据与统计摘要，支持五元组复用与改版失效提示。"""
    mcu, signals, counts = _review_pins(analysis)
    if not mcu:
        return {
            "mcu_designator": "",
            "mcu_name": "",
            "footprint": "",
            "rows": [],
            "allowed_roles": list(ALLOWED_OVERRIDE_ROLES),
            "allowed_polarities": list(ALLOWED_OVERRIDE_POLARITIES),
            "has_saved_overrides": False,
            "summary": {
                "total": 0,
                "pending_count": 0,
                "unknown_polarity_count": 0,
                "mux_review_count": 0,
                "changed_reconfirm_count": 0,
                "user_overridden_count": 0,
                "excluded_bringup_count": 0,
            },
        }

    saved_map = _saved_entries_map(saved_record)
    rows: list[dict[str, Any]] = []
    pending_count = 0
    unknown_polarity_count = 0
    mux_review_count = 0
    changed_reconfirm_count = 0
    user_overridden_count = 0
    excluded_bringup_count = 0

    for pin in signals:
        cur_tuple = make_pin_five_tuple(mcu, pin)
        mcu_des, footprint, pin_num, pin_name, net = cur_tuple
        auto_role = str(pin.get("role") or "GPIO")
        auto_pol = _auto_polarity_of(pin)
        role = auto_role
        pol = auto_pol
        exclude_bringup = False
        user_overridden = False
        stale_reason_zh = ""
        saved_entry = saved_map.get(pin_num)

        if not pin_num or counts[pin_num] != 1:
            stale_reason_zh = "物理脚号为空或重复，无法唯一确认，请检查原图"
        elif saved_entry is not None:
            old_tuple = _entry_five_tuple(saved_entry)
            if old_tuple == cur_tuple:
                sr = str(saved_entry.get("role") or "").strip().upper()
                sp = str(saved_entry.get("active_polarity") or "").strip().upper()
                if sr in ALLOWED_OVERRIDE_ROLES:
                    role = sr
                if sp in ALLOWED_OVERRIDE_POLARITIES:
                    pol = sp
                exclude_bringup = _enabled(saved_entry.get("exclude_bringup"))
                user_overridden = True
            else:
                stale_reason_zh = _diff_tuple_reason_zh(old_tuple, cur_tuple)

        if stale_reason_zh:
            review_status = "changed_reconfirm"
            changed_reconfirm_count += 1
            pending_count += 1
        elif user_overridden:
            review_status = "user_confirmed"
            user_overridden_count += 1
        elif role in {"LED", "BUTTON"} and pol == "UNKNOWN":
            review_status = "needs_polarity"
            unknown_polarity_count += 1
            pending_count += 1
        elif role in MUX_REVIEW_ROLES:
            review_status = "needs_mux_review"
            mux_review_count += 1
            pending_count += 1
        else:
            review_status = "confirmed"

        if exclude_bringup:
            excluded_bringup_count += 1

        raw_peers = pin.get("peers") if isinstance(pin.get("peers"), list) else []
        dict_peers = [peer for peer in raw_peers if isinstance(peer, dict)]
        peers = [
            f"{peer.get('designator', '')}.{peer.get('pin_num', '')}"
            for peer in dict_peers[:3]
            if peer.get("designator")
        ]
        target_part = next(
            (str(peer.get("designator") or "") for peer in dict_peers if peer.get("designator")),
            mcu_des,
        )
        is_sw_gpio = (
            bool(pin["software_gpio"])
            if "software_gpio" in pin
            else role not in {"POWER", "RESET_BOOT", "CLOCK", "SWD", "USB", "RF", "ANALOG"}
        )

        rows.append(
            {
                "pin_num": pin_num,
                "pin_name": pin_name,
                "net": net,
                "auto_role": auto_role,
                "role": role,
                "auto_polarity": auto_pol,
                "active_polarity": pol,
                "exclude_bringup": exclude_bringup,
                "software_gpio": is_sw_gpio,
                "user_overridden": user_overridden,
                "review_status": review_status,
                "stale_reason_zh": stale_reason_zh,
                "peers_preview": ", ".join(peers),
                "target_part": target_part,
                "five_tuple": list(cur_tuple),
            }
        )

    return {
        "mcu_designator": str(mcu.get("designator") or ""),
        "mcu_name": str(mcu.get("name") or ""),
        "footprint": str(mcu.get("footprint") or ""),
        "rows": rows,
        "allowed_roles": list(ALLOWED_OVERRIDE_ROLES),
        "allowed_polarities": list(ALLOWED_OVERRIDE_POLARITIES),
        "has_saved_overrides": bool(saved_map),
        "updated_at": saved_record.get("updated_at") if isinstance(saved_record, dict) else None,
        "summary": {
            "total": len(rows),
            "pending_count": pending_count,
            "unknown_polarity_count": unknown_polarity_count,
            "mux_review_count": mux_review_count,
            "changed_reconfirm_count": changed_reconfirm_count,
            "user_overridden_count": user_overridden_count,
            "excluded_bringup_count": excluded_bringup_count,
        },
    }


def apply_pin_overrides_to_analysis(
    analysis: dict[str, Any],
    saved_record: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """按五元组严格匹配将人工修正应用到分析副本（绝不改动 pin_num/pin_name/net 真值）。"""
    saved_map = _saved_entries_map(saved_record)
    if not saved_map or not analysis.get("mcu"):
        return analysis, {"applied_count": 0, "stale_count": 0, "excluded_count": 0, "stale_pins": []}

    patched = copy.deepcopy(analysis)
    mcu, signals, counts = _review_pins(patched)
    applied_count = 0
    stale_count = 0
    excluded_count = 0
    stale_pins: list[str] = []

    for pin in signals:
        cur_tuple = make_pin_five_tuple(mcu, pin)
        pin_num = cur_tuple[2]
        entry = saved_map.get(pin_num)
        if entry is None:
            continue
        if counts[pin_num] != 1 or _entry_five_tuple(entry) != cur_tuple:
            stale_count += 1
            stale_pins.append(f"{pin_num}/{cur_tuple[4]}")
            continue
        sr = str(entry.get("role") or "").strip().upper()
        sp = str(entry.get("active_polarity") or "").strip().upper()
        if sr in ALLOWED_OVERRIDE_ROLES:
            pin["role"] = sr
            if sr in _DEDICATED_NON_GPIO_ROLES:
                pin["software_gpio"] = False
        if sp in ALLOWED_OVERRIDE_POLARITIES:
            pin["active_polarity"] = sp
            pin["polarity_summary"] = _POLARITY_SUMMARY_ZH[sp]
        if _enabled(entry.get("exclude_bringup")):
            pin["exclude_from_bringup"] = True
            excluded_count += 1
        pin["user_confirmed"] = True
        applied_count += 1

    return patched, {
        "applied_count": applied_count,
        "stale_count": stale_count,
        "excluded_count": excluded_count,
        "stale_pins": stale_pins,
    }
