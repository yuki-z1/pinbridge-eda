"""L4 确定性硬件引脚约束初筛（零盲猜、零误报；不替代原厂数据手册人工签核）。"""

from __future__ import annotations

import re
from typing import Any

_ESP32_NON_CLASSIC_RE = re.compile(r"ESP32[-_]?(?:S\d+|C\d+|H\d+|P\d+)", re.IGNORECASE)
_CLASSIC_INPUT_ONLY_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:(?:GPIO|IO)0?(?:3[4-9])|SENSOR_V[PN])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_CLASSIC_FLASH_PIN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:GPIO|IO)0?(?:[6-9]|1[01])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_FLASH_NET_HINT_RE = re.compile(
    r"(?:FLASH|SPI_?HD|SPI_?WP|SPI_?CS0|SPI_?CLK|SPI_?D|SPI_?Q|SD_?DATA|SD_?CMD|SD_?CLK|SDIO)",
    re.IGNORECASE,
)
_DEBUG_PIN_NAME_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:SWDIO|SWCLK|JTMS|JTCK)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_STM32_SWD_PA_RE = re.compile(r"(?:^|[^A-Z0-9])PA1[34](?:$|[^A-Z0-9])", re.IGNORECASE)
_STM32_BACKUP_PC_RE = re.compile(r"(?:^|[^A-Z0-9])PC1[3-5](?:$|[^A-Z0-9])", re.IGNORECASE)
_DEBUG_NET_HINT_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:SWD|SWDIO|SWCLK|SWC|JTAG|JTMS|JTCK|TMS|TCK|DBG|DEBUG)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)


def detect_mcu_constraint_profile(mcu_name: str) -> dict[str, str]:
    """根据主控型号识别内置 L4 确定性规则集（未知芯片诚实回退为引脚名级检查）。"""
    upper = str(mcu_name or "").strip().upper()
    if "STM32" in upper:
        return {
            "profile_id": "stm32_generic",
            "profile_label_zh": "STM32 通用规则集（SWD/备份域弱驱脚）",
        }
    if "ESP32" in upper and not _ESP32_NON_CLASSIC_RE.search(upper):
        return {
            "profile_id": "esp32_classic",
            "profile_label_zh": "经典 ESP32 规则集（GPIO34-39 纯输入 / GPIO6-11 Flash）",
        }
    return {
        "profile_id": "generic_pin_name_only",
        "profile_label_zh": "仅通用引脚名初筛（未内置该芯片原厂封装手册规则）",
    }


def is_pin_input_only(mcu_name: str, pin_name: str) -> bool:
    """判断引脚是否属于确定性的纯输入脚（目前覆盖经典 ESP32 GPIO34-39 / SENSOR_VP / SENSOR_VN）。"""
    profile = detect_mcu_constraint_profile(mcu_name)["profile_id"]
    if profile == "esp32_classic":
        return bool(_CLASSIC_INPUT_ONLY_RE.search(str(pin_name or "")))
    return False


def evaluate_l4_pin_constraints(mcu: dict[str, Any] | None) -> dict[str, Any]:
    """执行 L4 确定性硬件引脚约束初筛，返回错误、提醒与分项状态摘要。"""
    if not isinstance(mcu, dict) or not mcu:
        return {
            "status": "not_applicable",
            "profile_id": "none",
            "profile_label_zh": "无主控 MCU",
            "datasheet_verified": False,
            "checked_pins": 0,
            "input_only_pins": [],
            "errors": [],
            "warnings": [],
            "display": "无可核验主控引脚",
            "summary_zh": "未识别主控 MCU，跳过 L4 硬件引脚约束初筛。",
        }

    mcu_name = str(mcu.get("name") or "")
    profile = detect_mcu_constraint_profile(mcu_name)
    profile_id = profile["profile_id"]
    pins = [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]

    checked_pins = 0
    input_only_pins: list[str] = []
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    for p in pins:
        pin_num = str(p.get("pin_num") or "")
        pin_name = str(p.get("pin_name") or "")
        net = str(p.get("net") or "")
        role = str(p.get("role") or "").strip().upper()
        checked_pins += 1

        # 1) 纯输入脚禁止输出驱动（error）
        if is_pin_input_only(mcu_name, pin_name):
            input_only_pins.append(f"{pin_num}/{pin_name}({net})")
            if role in {"LED", "PWM"}:
                errors.append(
                    {
                        "code": "INPUT_ONLY_OUTPUT_FORBIDDEN",
                        "pin_num": pin_num,
                        "pin_name": pin_name,
                        "net": net,
                        "message_zh": (
                            f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} 被标为 {role}，"
                            "但经典 ESP32 该脚为纯输入脚（无输出驱动能力），严禁生成输出驱动代码。"
                        ),
                    }
                )

        # 2) 经典 ESP32 片内 Flash 引脚冲突（warning）
        if (
            profile_id == "esp32_classic"
            and _CLASSIC_FLASH_PIN_RE.search(pin_name)
            and not _FLASH_NET_HINT_RE.search(net)
        ):
            warnings.append(
                {
                    "code": "INTERNAL_FLASH_PIN_CONFLICT",
                    "pin_num": pin_num,
                    "pin_name": pin_name,
                    "net": net,
                    "message_zh": (
                        f"引脚 {pin_num} ({pin_name}) 挂接业务网络 {net}，"
                        "经典 ESP32 的 GPIO6-11 通常连接片内 SPI Flash，复用可能导致启动异常，请核对模组手册。"
                    ),
                }
            )

        # 3) 调试接口被业务复用（warning）
        is_debug_pin = bool(_DEBUG_PIN_NAME_RE.search(pin_name)) or (
            profile_id == "stm32_generic" and bool(_STM32_SWD_PA_RE.search(pin_name))
        )
        if is_debug_pin and role not in {"SWD", "DEBUG"} and not _DEBUG_NET_HINT_RE.search(net):
            warnings.append(
                {
                    "code": "DEBUG_PIN_REPURPOSED",
                    "pin_num": pin_num,
                    "pin_name": pin_name,
                    "net": net,
                    "message_zh": (
                        f"调试接口引脚 {pin_num} ({pin_name}) 当前用于网络 {net} ({role})，"
                        "可能影响 SWD/JTAG 下载与在线调试，请确认是否有备用调试或恢复方式。"
                    ),
                }
            )

        # 4) STM32 备份域弱驱脚直驱 LED（warning）
        if profile_id == "stm32_generic" and _STM32_BACKUP_PC_RE.search(pin_name) and role == "LED":
            warnings.append(
                {
                    "code": "WEAK_DRIVE_BACKUP_DOMAIN_PIN",
                    "pin_num": pin_num,
                    "pin_name": pin_name,
                    "net": net,
                    "message_zh": (
                        f"引脚 {pin_num} ({pin_name}) 挂接 {net} (LED)，"
                        "STM32 备份域 PC13/PC14/PC15 输出驱动电流受限，建议确认灌/拉电流与限流电阻是否合规。"
                    ),
                }
            )

    if errors:
        status = "fail"
    elif warnings:
        status = "manual_check"
    elif checked_pins > 0:
        status = "pass"
    else:
        status = "not_applicable"

    display = (
        f"{profile['profile_label_zh']} ｜ 冲突 {len(errors)} ｜ 提醒 {len(warnings)}"
        if checked_pins > 0
        else "无可核验信号脚 (0/0)"
    )
    summary_zh = (
        f"L4 初筛完成：检查 {checked_pins} 脚，冲突 {len(errors)} 项，提醒 {len(warnings)} 项（未联网核验原厂数据手册）。"
    )
    return {
        "status": status,
        "profile_id": profile_id,
        "profile_label_zh": profile["profile_label_zh"],
        "datasheet_verified": False,
        "checked_pins": checked_pins,
        "input_only_pins": input_only_pins,
        "errors": errors,
        "warnings": warnings,
        "display": display,
        "summary_zh": summary_zh,
    }
