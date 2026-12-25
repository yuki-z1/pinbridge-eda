"""嵌入式引脚头文件、板级自检代码（Bring-up）生成与中文 DRC 诊断引擎。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import Any, Callable

from pinbridge_eda.llm_client import (
    LlmClientError,
    _extract_code_block,
    _unwrap_markdown_fence,
    build_bringup_source_prompt,
    build_engineering_report_prompt,
    enhance_with_verification_loop,
    sanitize_secrets_in_obj,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import (
    check_c_syntax,
    parse_gpio_port_bit,
    resolve_verification_level,
    verify_bringup_source_constraints,
    verify_generated_header,
)

_NON_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")


class FirmwareStorageError(OSError):
    def __init__(self, code: str, stage: str, target: str, cause: OSError):
        self.code = code
        self.stage = stage
        self.target = target
        reason = cause.strerror or str(cause)
        if "/" in reason or "\\" in reason:
            reason = os.strerror(cause.errno) if cause.errno is not None else "I/O failure"
        super().__init__(f"{code} [{stage}] {target}: {type(cause).__name__} {reason}")


def _cleanup_stage(tmp: tempfile.TemporaryDirectory) -> None:
    with suppress(OSError):
        tmp.cleanup()


class _FirmwareStage:
    """Move both staged files on write failure without replaying model calls."""

    def __init__(self, stack: ExitStack, out_path: Path, header: str):
        self.stack = stack
        self.out_path = out_path
        self.header = header
        self.directory: Path | None = None
        self.fallback = False

    def write(self, source: str | None = None) -> tuple[Path, Path]:
        while True:
            creating = self.directory is None
            target = "temporary directory"
            try:
                if creating:
                    kwargs = {} if self.fallback else {"dir": self.out_path}
                    tmp = tempfile.TemporaryDirectory(prefix=".pinbridge_stage_", **kwargs)
                    self.stack.callback(_cleanup_stage, tmp)
                    self.directory = Path(tmp.name)
                    creating = False
                    target = "board_pins.h"
                    (self.directory / target).write_text(self.header, encoding="utf-8")
                target = "bringup_test.c"
                if source is not None:
                    (self.directory / target).write_text(source, encoding="utf-8")
                return self.directory / "board_pins.h", self.directory / target
            except OSError as exc:
                if self.fallback:
                    code = "STAGE_CREATE_FAILED" if creating else "STAGE_WRITE_FAILED"
                    raise FirmwareStorageError(code, "stage", target, exc) from exc
                self.fallback = True
                self.directory = None


def _atomic_write_text(path: Path, text: str | bytes) -> None:
    """同目录临时文件原子写入文本，并在 Windows 瞬时句柄占用时短暂退避重试。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb" if isinstance(text, bytes) else "w",
            encoding=None if isinstance(text, bytes) else "utf-8",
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
            with suppress(OSError):
                Path(tmp).unlink(missing_ok=True)


def _write_output(path: Path, text: str) -> None:
    try:
        _atomic_write_text(path, text)
    except OSError as exc:
        raise FirmwareStorageError("OUTPUT_WRITE_FAILED", "write", path.name, exc) from exc


def _commit_files_transactional(header: Path, header_text: str, source: Path, source_text: str) -> None:
    previous = {}
    for path in (header, source):
        try:
            previous[path] = path.read_bytes()
        except FileNotFoundError:
            previous[path] = None
        except OSError as exc:
            raise FirmwareStorageError("OUTPUT_READ_FAILED", "snapshot", path.name, exc) from exc

    _write_output(header, header_text)
    try:
        _write_output(source, source_text)
    except FirmwareStorageError as failure:
        try:
            if previous[header] is None:
                header.unlink(missing_ok=True)
            else:
                _atomic_write_text(header, previous[header])
        except OSError as exc:
            raise FirmwareStorageError("OUTPUT_ROLLBACK_FAILED", "rollback", header.name, exc) from failure
        raise


def _sanitize_c_ident(name: str) -> str:
    """将网络名规范化为合法全大写 C 宏标识符前缀。"""
    cleaned = _NON_IDENT_RE.sub("_", name.strip()).strip("_").upper()
    if not cleaned:
        cleaned = "SIGNAL"
    if cleaned[0].isdigit():
        cleaned = f"NET_{cleaned}"
    return cleaned


def prepend_llm_source_banner(content: str, model_name: str, is_markdown: bool = False) -> str:
    """为大模型生成的产物首部补充明确来源署名与复核提示，避免与本机产物混淆。"""
    body = str(content or "")
    if not body.strip():
        return body
    model_label = str(model_name or "已配置大模型").strip() or "已配置大模型"
    head_preview = body[:320]
    if "生成来源" in head_preview and model_label in head_preview:
        return body
    if is_markdown:
        body = re.sub(
            r"^\s*>\s*\*\*?生成来源\*\*?[：:][^\r\n]*(?:\r?\n)+",
            "",
            body,
            count=1,
        )
        banner = f"> **生成来源**：大模型辅助生成（模型：`{model_label}`） · 仅供参考，通电与打样前请人工复核。\n\n"
    else:
        body = re.sub(
            r"^\s*/\*\s*生成来源[：:][^\r\n]*?\*/\s*(?:\r?\n)?",
            "",
            body,
            count=1,
        )
        banner = f"/* 生成来源：大模型辅助生成（模型：{model_label}） · 仅供参考，通电与打样前请人工核对 */\n"
    return banner + body


def _c_string_literal(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def translate_drc_violations(
    drc_items: list[Any] | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """将原生 SCH_Drc 报错与离线体检问题统一翻译为人话中文修复建议。"""
    translated: list[dict[str, Any]] = []

    for idx, raw in enumerate(drc_items or [], start=1):
        raw_text = json.dumps(raw, ensure_ascii=False) if not isinstance(raw, str) else raw
        upper = raw_text.upper()

        if "UNCONNECT" in upper or "FLOATING" in upper or "NO CONNECTION" in upper or "未连接" in raw_text:
            hint = "确认该引脚是否故意悬空；若确实不用请放置 NC（非连接）标识，否则补画导线或核对网络标签。"
            summary = f"检测到未连接/悬空引脚或导线（原始条目 #{idx}）"
        elif "DUPLICATE" in upper or "重复" in raw_text:
            hint = "存在重复位号或重名对象，请修改其中一个器件的位号（如 R1/R2）避免网表合并混乱。"
            summary = f"检测到器件位号或对象名称冲突（原始条目 #{idx}）"
        elif "CONFLICT" in upper or "SHORT" in upper or "冲突" in raw_text or "短路" in raw_text:
            hint = "同一网络上存在多个驱动输出或电源短路风险，请核对芯片引脚方向及电源网络命名。"
            summary = f"检测到潜在电气驱动冲突或短路风险（原始条目 #{idx}）"
        else:
            hint = "请在嘉立创EDA原理图面板定位该错误对象，核对引脚连接与电气属性后复跑 DRC。"
            summary = f"编辑器原生 DRC 提醒：{raw_text[:120]}"

        translated.append(
            {
                "source": "SCH_Drc",
                "code": f"EDA_DRC_{idx}",
                "severity": str(raw.get("severity") or "warning").lower() if isinstance(raw, dict) else "warning",
                "summary_zh": summary,
                "fix_hint_zh": hint,
                "raw": raw,
                "highlight_targets": [],
            }
        )

    fix_map = {
        "PCB_COMPONENT_OVERLAP_SUSPECT": "请在嘉立创 EDA 中核对同面器件丝印、焊盘和 3D 封装高度间距，确认是否存在真实物理干涉。",
        "PCB_SILKSCREEN_ON_PAD": "微调丝印位号或字符位置以避开焊盘开窗区域，避免贴片或焊接污染、丝印断字影响可读性。",
        "NET_CASE_MISMATCH": "将大小写不一致的网络标签统一为完全相同的拼写（例如全部改为 VCC_3V3），防止原理图看似相连实则断路。",
        "NET_TYPO_SUSPECT": "核对这两个高度相似的网络名是否属于手抖拼错（如 UART_TX 误写为 URAT_TX），统一后重新检查连通性。",
        "SINGLE_PIN_NET": "该命名网络全板仅连了 1 个引脚，极可能是网络标签拼错或漏连了对端器件，请定位后补连或删去多余标签。",
        "DUPLICATE_DESIGNATOR": "同一原理图出现重复位号，请在编辑器中重新编号或修正冲突位号后再生成固件代码。",
        "MISSING_FOOTPRINT": "打样/SMT 前需为器件补充 PCB 封装（如 0402、LQFP-48），否则无法导入 PCB。",
        "MISSING_LCSC_ID": "如需嘉立创 SMT 贴片，建议在器件属性绑定立创商城 C 码；仅手工焊或测试孔可忽略。",
        "I2C_MISSING_PULLUP": "I2C 为开漏总线，请在 SCL/SDA 上补充 2.2k~10k 外部上拉电阻至对应 IO 电压轨（或确认短期测试启用芯片内部弱上拉）。",
        "FLOATING_COMPONENT_TERMINAL": "该二端外设器件仅连接了一端，另一端悬空未构成电流回路，请核对原理图是否漏画接地/电源/对端连线。",
        "PIN_COUNT_MISMATCH": "该器件原理图符号提取脚数少于封装标称脚数，请对照原厂数据手册补全引脚并逐脚核验物理编号后再打样或上电。",
        "PCB_NET_MISMATCH": "原理图与 PCB 焊盘网络分配存在差异，请在嘉立创EDA中执行「设计 -> 更新 PCB」并跑通原生 ERC/DRC。",
        "MCU_UNCONNECTED_SUSPECT": "主控物理引脚较多但解析连通脚数为 0 或极端偏低，可能存在未兼容的符号坐标变换或工程结构；建议在嘉立创EDA专业版核对原图连线，或改用客户端导出网表 / 追加 --live 核对。",
        "TYPEC_CC_MISSING_PULLDOWN": "为 Type-C 连接器的 CC1 与 CC2 引脚分别串接一颗 5.1kΩ 电阻到 GND（或接入 PD/CC 协议芯片），确保双头 Type-C 线能正常触发 5V 供电。",
        "IC_POWER_PIN_UNCONNECTED": "检查芯片/功能模块未连接的供电与地引脚（或全板大面积悬空引脚），确认导线端点已贴合引脚格点；若确属无需使用的引脚请显式放置 NC 标识。",
        "MCU_IO_SHORT_SUSPECT": "核实主控同一网络上的两个信号引脚是否属于误连短接；若非有意并联（如 ADC/比较器并接），请拆开连线防止程序输出相反电平烧毁端口。",
        "POWER_RAIL_NO_DECOUPLING": "在该主供电轨与 GND 之间就近芯片电源脚补充 100nF 陶瓷去耦电容及 10uF 储能电容，降低电源纹波与上电复位风险。",
    }
    for issue in (diagnostics or {}).get("issues") or []:
        code = issue.get("code", "DIAG")
        translated.append(
            {
                "source": "TopologyDiagnostics",
                "code": code,
                "severity": issue.get("severity", "warning"),
                "summary_zh": issue.get("message", ""),
                "fix_hint_zh": fix_map.get(code, "请根据提示核对对应器件或网络。"),
                "highlight_targets": issue.get("targets", []),
            }
        )

    return translated


def _classify_blocking_gate(analysis: dict[str, Any]) -> tuple[str | None, list[str], str]:
    """分级门禁检查：严格区分「文件不完整/空壳工程」、「解析/电气错误」与「图纸层缺少主控」。"""
    health = analysis.get("project_health") or {}
    if (health.get("status") == "incomplete" or health.get("is_orphan_index")
            or (health and not health.get("has_schematics"))):
        summary = health.get("summary_zh") or "检测到当前 .eprj3 缺少同目录配套原理图文件（sch/*/*.esch2）"
        return (
            "INCOMPLETE_PROJECT",
            [f"工程文件不完整：{summary}"],
            "检测到当前 .eprj3 缺少同目录配套原理图文件，请保留完整工程文件夹后再打开（需同时包含 .eprj3 与 sch/*/*.esch2 目录），"
            "或在嘉立创EDA专业版中打开工程后直接联动。",
        )

    if health.get("status") == "no_components" or (
        analysis.get("component_count", 0) == 0 and (analysis.get("schematic_count") or 0) > 0
    ):
        return (
            "INCOMPLETE_PROJECT",
            ["已读取原理图图页，但未解析出任何电路器件（器件数为 0）"],
            "原理图图纸为空或没有有效器件，请确认工程在嘉立创EDA中已保存后再试。",
        )

    sanity_reasons: list[str] = []
    other_reasons: list[str] = []
    parse_warnings = analysis.get("parse_warnings") or []
    if parse_warnings:
        other_reasons.append(f"存在 {len(parse_warnings)} 条 .eprj3 文件解析告警（疑似损坏或截断记录）")
    for issue in (analysis.get("diagnostics") or {}).get("issues") or []:
        if issue.get("severity") == "error":
            text = f"{issue.get('code')}: {issue.get('message')}"
            if issue.get("code") == "MCU_UNCONNECTED_SUSPECT":
                sanity_reasons.append(text)
            else:
                other_reasons.append(text)
    if sanity_reasons and not other_reasons and analysis.get("mcu"):
        return (
            "PARSE_SANITY_WARNING",
            sanity_reasons,
            "可能存在未兼容的符号坐标变换或工程结构，建议核对原图或改用嘉立创客户端导出网表"
            "（也可尝试 analyze --live 读取客户端实时网表核对；确认无误时可加 --allow-warnings 强制生成）。",
        )
    if sanity_reasons and other_reasons:
        return (
            "ELECTRICAL_OR_PARSE_ERROR",
            sanity_reasons + other_reasons,
            "检测到主控解析脱网嫌疑及其他文件解析告警/电气冲突；可能存在未兼容的符号坐标变换或工程结构，"
            "建议先核对原图、修复冲突或改用嘉立创客户端导出网表。",
        )
    if other_reasons:
        return (
            "ELECTRICAL_OR_PARSE_ERROR",
            other_reasons,
            "检测到文件解析告警或严重电气冲突。请先按诊断列表修好原理图连线或清理损坏记录；"
            "如果本地解析告警较多，也可尝试切换 --live 模式读取编辑器实时网表。",
        )

    if not analysis.get("mcu"):
        return (
            "NO_MCU_FOUND",
            ["未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 --mcu <位号> 手动指定"],
            "未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 --mcu <位号> 手动指定"
            "（纯电源板或接口转接板无需生成单片机引脚代码）。",
        )

    return None, [], ""


def _collect_blocking_reasons(analysis: dict[str, Any]) -> list[str]:
    _, reasons, _ = _classify_blocking_gate(analysis)
    return reasons


def _match_signal_keyword(net_name: str, keywords: tuple[str, ...]) -> bool:
    """按英文字符边界匹配信号关键词，兼容 SCL1/SDA1/CS1 等数字后缀并防止 SCLK 误命中 SCL。"""
    upper = str(net_name or "").upper()
    return any(re.search(rf"(?<![A-Z]){re.escape(kw)}(?![A-Z])", upper) for kw in keywords)


def _extract_i2c_bus_name(net_name: str) -> str:
    """从 I2C 网络名提取稳定总线名（如 I2C1 / I2C2 / OLED_I2C1 / I2C）。"""
    upper = str(net_name or "").strip().upper()
    m_i2c = re.search(r"(?<![A-Z])I2C(\d*)", upper)
    if m_i2c:
        prefix = upper[: m_i2c.start()].strip("_")
        bus_tag = f"I2C{m_i2c.group(1)}"
        return f"{prefix}_{bus_tag}" if prefix else bus_tag
    m_sig = re.search(r"(?<![A-Z])(?:SCL|SDA)(\d*)", upper)
    if m_sig:
        prefix = upper[: m_sig.start()].strip("_")
        suffix = m_sig.group(1)
        if suffix and prefix:
            return f"{prefix}_I2C{suffix}"
        if suffix:
            return f"I2C{suffix}"
        if prefix:
            return prefix
    return "I2C"


def _extract_spi_bus_name(net_name: str) -> str:
    """从 SPI 网络名提取稳定总线名（如 SPI1 / IMU / FLASH / SPI）。"""
    upper = str(net_name or "").strip().upper()
    m_spi = re.search(r"(?<![A-Z])SPI(\d*)", upper)
    if m_spi:
        prefix = upper[: m_spi.start()].strip("_")
        bus_tag = f"SPI{m_spi.group(1)}"
        return f"{prefix}_{bus_tag}" if prefix else bus_tag
    m_sig = re.search(r"(?<![A-Z])(?:SCLK|SCK|MOSI|MISO|NSS|CSN|CS)(\d*)", upper)
    if m_sig:
        prefix = upper[: m_sig.start()].strip("_")
        suffix = m_sig.group(1)
        if suffix and prefix:
            return f"{prefix}_SPI{suffix}"
        if suffix:
            return f"SPI{suffix}"
        if prefix:
            return prefix
    return "SPI"


def _is_pin_software_gpio(pin: dict[str, Any]) -> bool:
    """判断引脚是否可作为软件 GPIO 操作，兼容未显式携带 software_gpio 字段的精简对象。"""
    if "software_gpio" in pin:
        return bool(pin["software_gpio"])
    return pin.get("role") not in {"POWER", "RESET_BOOT", "CLOCK", "SWD", "USB", "RF", "ANALOG"}


_parse_gpio_port_bit = parse_gpio_port_bit


def _resolve_led_active_level(pin: dict[str, Any]) -> int | None:
    """解析 LED 有效电平：优先使用结构化 active_polarity，未知或含糊一律返回 None（绝不默认高电平）。"""
    structured = str(pin.get("active_polarity") or "").strip().upper()
    if structured in {"ACTIVE_LOW", "ACTIVE_HIGH", "UNKNOWN"}:
        return {"ACTIVE_LOW": 0, "ACTIVE_HIGH": 1, "UNKNOWN": None}[structured]

    hints = pin.get("drive_hints")
    if isinstance(hints, list):
        has_low = "active_low" in hints
        has_high = "active_high" in hints
        if has_low and not has_high:
            return 0
        if has_high and not has_low:
            return 1
        if has_low and has_high:
            return None

    polarity = str(pin.get("polarity_summary") or "")
    text_low = ("低电平有效" in polarity) or ("低有效" in polarity)
    text_high = ("高电平有效" in polarity) or ("高有效" in polarity)
    if text_low and not text_high:
        return 0
    if text_high and not text_low:
        return 1
    return None


def _build_pin_ident_map(signal_pins: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    """为所有非电源信号引脚生成与 board_pins.h 一致且无重名的 C 宏前缀。"""
    used_prefixes: set[str] = set()
    mapping: dict[tuple[str, str], str] = {}
    for p in signal_pins:
        net = str(p.get("net") or "")
        pin_num = str(p.get("pin_num") or "")
        prefix = f"PIN_{_sanitize_c_ident(net)}"
        if prefix in used_prefixes:
            prefix = f"{prefix}_P{_sanitize_c_ident(pin_num)}"
        used_prefixes.add(prefix)
        mapping[(pin_num, net)] = prefix
    return mapping


def _all_signal_pins(mcu: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]


def _bringup_gpio_targets(bringup_pins: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        p for role in ("BUTTON", "LED") for p in bringup_pins
        if p.get("role") == role and _is_pin_software_gpio(p) and str(p.get("pin_num") or "").isdigit()
    ][:8]


def _build_bringup_bus_plan(all_signal_pins: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按原图归组后再应用排除规则，避免把已排除的片选误判为原图无片选。"""
    i2c_groups: dict[str, list[dict[str, Any]]] = {}
    spi_groups: dict[str, list[dict[str, Any]]] = {}
    for p in all_signal_pins:
        net = str(p["net"])
        role = p.get("role")
        if role == "I2C" or _match_signal_keyword(net, ("SCL", "SDA", "I2C")):
            i2c_groups.setdefault(_extract_i2c_bus_name(net), []).append(p)
        elif role == "SPI" or _match_signal_keyword(net, ("SCLK", "SCK", "MOSI", "MISO", "SPI", "NSS", "CS", "CSN")):
            spi_groups.setdefault(_extract_spi_bus_name(net), []).append(p)

    def partition(pins, signals):
        groups = {key: [] for key in (*signals, "other")}
        for pin in pins:
            key = next((k for k, words in signals.items() if _match_signal_keyword(pin["net"], words)), "other")
            groups[key].append(pin)
        return groups

    def excluded(pins):
        return list(dict.fromkeys(str(p["net"]) for p in pins if p.get("exclude_from_bringup")))

    def first_net(pins):
        return str(pins[0]["net"]) if pins else None

    i2c_buses, skipped_i2c_buses = [], []
    for bus, pins in i2c_groups.items():
        parts = partition(pins, {"scl": ("SCL",), "sda": ("SDA",)})
        scl, sda = first_net(parts["scl"]), first_net(parts["sda"])
        pair = f"{scl}/{sda}" if scl and sda else (scl or sda or "/".join(str(p["net"]) for p in parts["other"]))
        label = f"{bus}({pair})" if pair else bus
        blocked = excluded(pins)
        if blocked:
            skipped_i2c_buses.append({
                "bus": bus, "label": label, "excluded_nets": blocked,
                "reason_zh": "用户已排除 I2C 信号 " + ", ".join(blocked),
            })
        else:
            i2c_buses.append({"bus": bus, "label": label, "scl": scl, "sda": sda, "complete": bool(scl and sda)})

    # 仅有一条核心总线时，先合并 FLASH_CS 等无独立编号的孤立片选。
    signals = {"clk": ("SCLK", "SCK"), "mosi": ("MOSI",), "miso": ("MISO",), "cs": ("CS", "NSS", "CSN")}
    groups = {bus: partition(pins, signals) for bus, pins in spi_groups.items()}
    cores = [bus for bus, parts in groups.items() if any(parts[k] for k in ("clk", "mosi", "miso", "other"))]
    if len(cores) == 1:
        primary = cores[0]
        for bus in list(groups):
            if bus != primary and not re.search(r"\d+$", bus):
                groups[primary]["cs"].extend(groups.pop(bus)["cs"])

    spi_buses, skipped_spi_buses = [], []
    for bus, parts in groups.items():
        shared = [p for key, pins in parts.items() if key != "cs" for p in pins]
        blocked = excluded(shared)
        orig_cs_pins = parts["cs"]
        excluded_cs_nets = excluded(orig_cs_pins)
        active_cs_pins = [
            p for p in orig_cs_pins if not p.get("exclude_from_bringup")
            and str(p.get("pin_num") or "").isdigit() and _is_pin_software_gpio(p)
        ]
        clk = first_net(parts["clk"])
        detail = clk or "/".join(str(p["net"]) for p in shared)
        if blocked or (orig_cs_pins and not active_cs_pins):
            if blocked:
                reason = "用户已排除 SPI 共享信号 " + ", ".join(blocked)
            elif all(p.get("exclude_from_bringup") for p in orig_cs_pins):
                reason = "全部片选脚已被用户排除自检，禁止回退默认探测"
            else:
                reason = "无可探测的数字软件 GPIO 片选，禁止回退默认探测"
            skipped_spi_buses.append({
                "bus": bus, "label": f"{bus}({detail})" if detail else bus,
                "excluded_nets": blocked + excluded_cs_nets, "excluded_cs_nets": excluded_cs_nets,
                "reason_zh": reason,
            })
            continue
        cs_nets = [str(p["net"]) for p in active_cs_pins]
        detail = ", ".join(cs_nets) or detail
        spi_buses.append({
            "bus": bus, "clk": clk, "mosi": first_net(parts["mosi"]), "miso": first_net(parts["miso"]),
            "cs_nets": cs_nets, "cs_pin_nums": [str(p["pin_num"]) for p in active_cs_pins],
            "excluded_cs_nets": excluded_cs_nets, "label": f"{bus}({detail})" if detail else bus,
        })
    return {
        "i2c_buses": i2c_buses, "skipped_i2c_buses": skipped_i2c_buses,
        "spi_buses": spi_buses, "skipped_spi_buses": skipped_spi_buses,
    }


def summarize_bringup_topology(analysis: dict[str, Any]) -> dict[str, Any]:
    """保留原图外设识别，自检阶段与计数只包含实际生成的项目。"""
    all_signal_pins = _all_signal_pins(analysis.get("mcu") or {})
    bringup_pins = [p for p in all_signal_pins if not p.get("exclude_from_bringup")]
    plan = _build_bringup_bus_plan(all_signal_pins)
    i2c_buses, spi_buses = plan["i2c_buses"], plan["spi_buses"]
    spi_cs_count = sum(len(b["cs_nets"]) for b in spi_buses)
    key_peripherals: list[str] = []
    seen_periph: set[str] = set()
    for p in all_signal_pins:
        for peer in p.get("peers") or []:
            des = str(peer.get("designator") or "").strip()
            name = str(peer.get("name") or "").strip()
            des_up = des.upper()
            if des_up.startswith(("U", "IC", "OLED", "LCD", "IMU", "FLASH", "EEPROM", "SENSOR")):
                label = f"{des}({name})" if name and name.upper() != des_up else des
                if label and label not in seen_periph:
                    seen_periph.add(label)
                    key_peripherals.append(label)

    led_pins = [p for p in bringup_pins if p.get("role") == "LED" and _is_pin_software_gpio(p)]
    button_pins = [p for p in bringup_pins if p.get("role") == "BUTTON" and _is_pin_software_gpio(p)]
    gpio_pins = [p for p in bringup_pins if p.get("role") == "GPIO" and _is_pin_software_gpio(p)]
    uart_pins = [p for p in bringup_pins if p.get("role") == "UART"]

    gpio_test_items = len(_bringup_gpio_targets(bringup_pins))

    stages: list[str] = []
    if gpio_test_items > 0:
        stages.append("gpio_and_keys")
    if i2c_buses:
        stages.append("i2c_buses")
    if spi_buses:
        stages.append("spi_devices")

    generated_test_count = gpio_test_items + len(i2c_buses) + sum(max(1, len(g["cs_nets"])) for g in spi_buses)
    i2c_desc = ", ".join(b["label"] for b in i2c_buses) if i2c_buses else "无"
    spi_desc = ", ".join(b["label"] for b in spi_buses) if spi_buses else "无"
    periph_desc = ", ".join(key_peripherals[:8]) if key_peripherals else "无"
    summary_line_zh = (
        f"I2C×{len(i2c_buses)}({i2c_desc}) | SPI×{len(spi_buses)}({spi_desc}) | "
        f"关键外设×{len(key_peripherals)}({periph_desc}) | 自检项×{generated_test_count}"
    )

    return {
        **plan,
        "i2c_bus_count": len(i2c_buses),
        "spi_bus_count": len(spi_buses),
        "spi_cs_count": spi_cs_count,
        "key_peripherals": key_peripherals,
        "key_peripheral_count": len(key_peripherals),
        "led_count": len(led_pins),
        "button_count": len(button_pins),
        "uart_pin_count": len(uart_pins),
        "gpio_pin_count": len(gpio_pins),
        "stages": stages,
        "generated_test_count": generated_test_count,
        "summary_line_zh": summary_line_zh,
    }


_MUX_REVIEW_ROLES = frozenset({"I2C", "SPI", "UART", "PWM", "ADC", "USB", "CAN"})


def _evaluate_l4_for_breakdown(mcu: dict[str, Any] | None) -> dict[str, Any]:
    from .l4_pin_constraints import evaluate_l4_pin_constraints

    return evaluate_l4_pin_constraints(mcu)


def build_verification_breakdown(
    analysis: dict[str, Any],
    verify_res: dict[str, Any] | None = None,
    syntax_res: dict[str, Any] | None = None,
    *,
    bringup_summary: dict[str, Any] | None = None,
    hal_target: str = "generic",
    override_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构建 7 项独立可信度矩阵与自检运行模式摘要，禁止用单一总百分比掩盖未核验维度。"""
    mcu = analysis.get("mcu") or {}
    pins = [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]
    summary = bringup_summary or (summarize_bringup_topology(analysis) if mcu else {})

    ver = verify_res or {}
    syn = syntax_res or {}
    ovr = override_summary or {}

    exp_count = int(ver.get("expected_signal_pins") or 0)
    matched_count = int(ver.get("checked_pins") or 0)
    applicable = ver.get("coverage_applicable")
    if applicable is None:
        applicable = exp_count > 0
    if not applicable:
        netlist_status = "not_applicable"
        netlist_display = str(ver.get("coverage_display") or "无可核验信号脚 (0/0)")
        missing_count = 0
    else:
        cov_val = ver.get("signal_coverage")
        ver_errors = ver.get("errors")
        gpio_only_error_prefixes = (
            "FORBIDDEN_DEDICATED_GPIO_MACRO:",
            "INCOMPLETE_GPIO_MAPPING:",
            "GPIO_PORT_MISMATCH:",
            "GPIO_BIT_MISMATCH:",
            "GPIO_MASK_MISMATCH:",
            "GPIO_MASK_WIDTH_OVERFLOW:",
            "UNVERIFIED_GPIO_MACRO:",
        )
        is_gpio_only_fail = (
            cov_val == 1.0
            and isinstance(ver_errors, list)
            and len(ver_errors) > 0
            and all(str(e).startswith(gpio_only_error_prefixes) for e in ver_errors)
        )
        netlist_status = "pass" if (ver.get("ok") or is_gpio_only_fail) else "fail"
        netlist_display = str(
            ver.get("coverage_display")
            or (f"{cov_val * 100:.1f}% ({matched_count}/{exp_count})" if isinstance(cov_val, (int, float)) else f"{matched_count}/{exp_count}")
        )
        missing_count = max(0, exp_count - matched_count)
    mcu_des = str(mcu.get("designator") or "")
    mcu_name = str(mcu.get("name") or "")

    gpio_raw = ver.get("gpio_mapping") if isinstance(ver.get("gpio_mapping"), dict) else {}
    g_checked = int(gpio_raw.get("checked") or 0)
    g_errors = int(gpio_raw.get("errors") or 0)
    g_skipped = int(gpio_raw.get("skipped_unmapped") or 0)
    g_incomplete = int(gpio_raw.get("incomplete") or 0)
    g_omitted = int(gpio_raw.get("omitted") or 0)
    if g_errors or g_incomplete:
        gpio_status = "fail"
    elif g_omitted:
        gpio_status = "not_executed"
    elif g_checked > 0:
        gpio_status = "pass"
    else:
        gpio_status = "not_applicable"
    gpio_display = f"已核验 {g_checked} 项 ｜ 冲突 {g_errors} 项 ｜ 未映射跳过 {g_skipped} 项"

    if g_incomplete or g_omitted:
        gpio_display += f" ｜ 残缺 {g_incomplete} 项 ｜ 省略未核验 {g_omitted} 项"

    auto_confirmed = 0
    user_confirmed = 0
    unknown_polarity = 0
    unknown_led_nets: list[str] = []
    excluded_bringup_nets: list[str] = []
    mux_unverified = 0
    total_led_button = 0
    for p in pins:
        role = str(p.get("role") or "")
        net = str(p.get("net") or "")
        if p.get("exclude_from_bringup") is True and net:
            excluded_bringup_nets.append(net)
        if role in {"LED", "BUTTON"} and _is_pin_software_gpio(p):
            total_led_button += 1
            pol = str(p.get("active_polarity") or "").strip().upper()
            if p.get("user_confirmed") is True and pol in {"ACTIVE_LOW", "ACTIVE_HIGH"}:
                user_confirmed += 1
            elif pol in {"ACTIVE_LOW", "ACTIVE_HIGH"} or (pol not in {"UNKNOWN"} and _resolve_led_active_level(p) is not None):
                auto_confirmed += 1
            else:
                unknown_polarity += 1
                if role == "LED" and p.get("exclude_from_bringup") is not True and net:
                    unknown_led_nets.append(net)
        if role in _MUX_REVIEW_ROLES and p.get("user_confirmed") is not True:
            mux_unverified += 1

    if unknown_polarity > 0 or mux_unverified > 0:
        pol_status = "manual_check"
    elif total_led_button > 0:
        pol_status = "pass"
    else:
        pol_status = "not_applicable"
    pol_display = (
        f"自动识别 {auto_confirmed} ｜ 人工确认 {user_confirmed} ｜ "
        f"极性未知 {unknown_polarity} ｜ 复用待核验 {mux_unverified}"
    )

    compiler_name = syn.get("compiler")
    compiler_checked = bool(syn.get("compiler_checked"))
    if compiler_name in ("gcc", "clang"):
        compiler_args = f"{compiler_name} -fsyntax-only -Wall"
    elif compiler_name == "sdcc":
        compiler_args = "sdcc -c"
    else:
        compiler_args = None
    if syntax_res is None:
        c_status = "not_executed"
        c_display = "未执行 C 语法检查"
    elif not syn.get("ok"):
        c_status = "fail"
        c_display = f"{compiler_args or '静态检查'} 未通过"
    elif compiler_checked:
        c_status = "pass"
        c_display = f"宿主编译器实测通过（{compiler_args}）"
    else:
        c_status = "static_only"
        c_display = "仅静态括号/注释检查（未检测到 C 编译器）"

    hal_norm = (hal_target or "generic").strip().lower()
    if hal_norm == "stm32":
        sdk_display = "已生成 hal/stm32_hal.c 适配骨架，未执行 arm-none-eabi-gcc 目标 SDK 编译与链接"
        mode_label = "stm32_hal_skeleton"
        mode_note = "已导出物理分离的 pinbridge_hal.h 与 hal/stm32_hal.c 适配层；需接入 STM32 HAL 工程并完成目标工具链编译。"
    elif hal_norm == "stc51":
        sdk_display = "已生成 hal/stc51_hal.c（兼容 SDCC 4.5.0 C89/8051），未执行实物开发板烧录"
        mode_label = "stc51_hal_adapter"
        mode_note = "已导出 pinbridge_hal.h 与 hal/stc51_hal.c（含端口位映射、安全关断极性初始化与软件 I2C 探测桩）；实板烧录与上电仍需人工确认。"
    elif hal_norm == "esp32":
        sdk_display = "已生成 hal/esp32_hal.c 与 hal/CMakeLists.txt.esp32.example 适配骨架，未执行 ESP-IDF 目标工具链编译与链接"
        mode_label = "esp32_hal_skeleton"
        mode_note = "已导出 pinbridge_hal.h、hal/esp32_hal.c 与 hal/CMakeLists.txt.esp32.example（纯输入脚硬禁输出，兼容 ESP-IDF v5 i2c_master.h 条件编译）；需接入 ESP-IDF 工程完成目标工具链编译。"
    elif hal_norm == "ch32":
        sdk_display = "已生成 hal/ch32_hal.c 与 hal/Makefile.ch32.example 适配骨架，未执行 riscv-none-elf-gcc 目标 SDK 编译与链接"
        mode_label = "ch32_hal_skeleton"
        mode_note = "已导出 pinbridge_hal.h、hal/ch32_hal.c 与 hal/Makefile.ch32.example（自动去重端口时钟使能）；需接入 WCH 标准外设库工程完成目标工具链编译。"
    else:
        sdk_display = "未执行目标 MCU SDK 编译与链接"
        mode_label = "generic_stub_template"
        mode_note = "当前为未接入硬件驱动的通用模板（默认返回 PINBRIDGE_ERR_NOT_IMPLEMENTED，仅 -DPINBRIDGE_SIMULATION_ONLY 启用模拟演示）。"

    enabled_stages = list(summary.get("stages") or [])
    skipped_stages: list[dict[str, str]] = []
    if "gpio_and_keys" not in enabled_stages:
        skipped_stages.append({"stage": "gpio_and_keys", "reason": "未检测到可软件控制的 LED/按键引脚（或已全部排除）"})
    for stage, kind in (("i2c_buses", "i2c"), ("spi_devices", "spi")):
        if stage not in enabled_stages:
            skipped = summary.get(f"skipped_{kind}_buses") or []
            reason = f"未识别到 {kind.upper()} 总线"
            if skipped:
                reason = f"已按用户排除规则跳过全部 {kind.upper()} 总线探测"
                if not all(b["excluded_nets"] for b in skipped):
                    reason = "；".join(b["reason_zh"] for b in skipped)
            skipped_stages.append({"stage": stage, "reason": reason})

    if unknown_led_nets:
        mode_note += f" 其中 {len(unknown_led_nets)} 个 LED 引脚极性未知，已跳过主动输出驱动并列为待人工确认。"
    if excluded_bringup_nets:
        mode_note += f" 已按人工确认排除自检引脚 {len(excluded_bringup_nets)} 个。"

    return {
        "netlist_coverage": {
            "status": netlist_status,
            "matched": matched_count,
            "expected": exp_count,
            "applicable": bool(applicable),
            "display": netlist_display,
            "mcu_designator": mcu_des,
            "mcu_name": mcu_name,
            "missing_count": missing_count,
        },
        "gpio_mapping": {
            "status": gpio_status,
            "checked": g_checked,
            "incomplete": g_incomplete,
            "omitted": g_omitted,
            "errors": g_errors,
            "skipped_unmapped": g_skipped,
            "display": gpio_display,
        },
        "hardware_constraints": _evaluate_l4_for_breakdown(mcu),
        "polarity_and_mux": {
            "status": pol_status,
            "auto_confirmed": auto_confirmed,
            "user_confirmed": user_confirmed,
            "unknown": unknown_polarity,
            "mux_unverified": mux_unverified,
            "total_led_button": total_led_button,
            "applied_overrides": int(ovr.get("applied_count") or 0),
            "excluded_bringup_count": len(excluded_bringup_nets),
            "display": pol_display,
        },
        "c_syntax": {
            "status": c_status,
            "compiler_checked": compiler_checked,
            "compiler": compiler_name,
            "compiler_args": compiler_args,
            "display": c_display,
        },
        "target_sdk_build": {
            "status": "not_executed",
            "hal_target": hal_norm,
            "toolchain": None,
            "display": sdk_display,
        },
        "hardware_validation": {
            "status": "not_executed",
            "display": "未执行实物开发板烧录、上电与实测",
        },
        "bringup_mode_summary": {
            "mode": mode_label,
            "hal_target": hal_norm,
            "enabled_stages": enabled_stages,
            "skipped_stages": skipped_stages,
            "unknown_polarity_skipped": unknown_led_nets,
            "excluded_bringup_pins": excluded_bringup_nets,
            "note_zh": mode_note,
        },
    }


def render_board_pins_h(analysis: dict[str, Any]) -> str:
    """根据主控真实网表拓扑生成带 @pinbridge 校验标记的 ANSI C 头文件。"""
    mcu = analysis["mcu"]
    proj_name = analysis.get("project_name") or "PinBridgeBoard"
    guard = f"PINBRIDGE_{_sanitize_c_ident(proj_name)}_BOARD_PINS_H"

    lines = [
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "/*",
        f" * PinBridge-EDA 自动生成硬件引脚映射头文件",
        f" * 生成来源: 本机按原理图网表提取（非大模型生成）",
        f" * 目标工程: {proj_name}",
        f" * 主控芯片: {mcu['designator']} ({mcu['name']}, {mcu.get('footprint', '')})",
        " * 规范: 封装物理脚号 (*_NUM / *_PACKAGE_PIN) 与 MCU GPIO 端口位号 (*_GPIO_PORT / *_GPIO_BIT / *_GPIO_MASK) 严格分离，严禁将封装脚号直接传给 HAL GPIO 位掩码参数",
        " * 警告: 本文件由真实原理图网表自动提取并经引脚网表一致性门禁核对，请勿手工伪造 @pinbridge 标记",
        " */",
        "",
        f"#define BOARD_MCU_DESIGNATOR {_c_string_literal(mcu['designator'])}",
        f"#define BOARD_MCU_PART_NAME {_c_string_literal(mcu['name'])}",
        "",
    ]

    all_signal_pins = _all_signal_pins(mcu)
    ident_map = _build_pin_ident_map(all_signal_pins)

    for p in all_signal_pins:
        net = str(p["net"])
        pin_num = str(p["pin_num"])
        pin_name = str(p["pin_name"])
        role = str(p["role"])

        prefix = ident_map[(pin_num, net)]

        peers_desc = ", ".join(
            f"{peer['designator']}.{peer['pin_num']}({peer['name']})" for peer in (p.get("peers") or [])[:4]
        )
        pin_literal = pin_num if pin_num.isdigit() else _c_string_literal(pin_num)

        is_sw_gpio = _is_pin_software_gpio(p)
        hw_note = "" if is_sw_gpio else " 【专用硬件脚，禁止软件 GPIO 操作】"
        safe_net_tag = net.replace("*/", "* /").replace("/*", "/ *")
        lines.append(f"/* [{role}] {mcu['designator']}.{pin_num} ({pin_name}) -> 对端: {peers_desc or '无'}{hw_note} */")
        lines.append(f"#define {prefix}_NUM {pin_literal} /* @pinbridge pin={pin_num} net={safe_net_tag} */")
        lines.append(f"#define {prefix}_PACKAGE_PIN {pin_literal}")
        if is_sw_gpio:
            gpio_info = _parse_gpio_port_bit(pin_name)
            if gpio_info is not None:
                gpio_port, gpio_bit = gpio_info
                lines.append(f"#define {prefix}_GPIO_PORT {_c_string_literal(gpio_port)}")
                lines.append(f"#define {prefix}_GPIO_BIT {gpio_bit}U")
                mask_expr = f"(1ULL << {gpio_bit})" if gpio_bit >= 32 else f"(1U << {gpio_bit})"
                lines.append(f"#define {prefix}_GPIO_MASK {mask_expr}")
        lines.append(f"#define {prefix}_NET {_c_string_literal(net)}")
        lines.append(f"#define {prefix}_MCU_PIN {_c_string_literal(pin_name)}")
        lines.append("")

    lines.append(f"#endif /* {guard} */")
    lines.append("")
    return "\n".join(lines)


def render_bringup_test_c(analysis: dict[str, Any], *, use_hal_header: bool = False) -> str:
    """生成严格 ANSI C / SDCC 兼容的板级最小硬件自检（Bring-up）代码。"""
    mcu = analysis["mcu"]
    all_signal_pins = _all_signal_pins(mcu)
    ident_map = _build_pin_ident_map(all_signal_pins)
    summary = summarize_bringup_topology(analysis)

    bringup_pins = [p for p in all_signal_pins if not p.get("exclude_from_bringup")]
    gpio_targets = _bringup_gpio_targets(bringup_pins)
    has_led = any(p.get("role") == "LED" for p in gpio_targets)
    has_button = any(p.get("role") == "BUTTON" for p in gpio_targets)
    manual_target_label = "LED/KEY" if has_led and has_button else (
        "LED" if has_led else "KEY" if has_button else "manual-check stages"
    )

    def comment(text: str) -> str:
        safe = " ".join(text.splitlines()).replace("/*", "/ *").replace("*/", "* /")
        return f"/* {safe} */"

    lines = [
        "/* 生成来源: 本机按原理图网表提取（非大模型生成） */",
        '#include "board_pins.h"',
        *(('#include "pinbridge_hal.h"',) if use_hal_header else ()),
        "",
        comment(f"自检范围摘要: {summary['summary_line_zh']}"),
    ]
    if not use_hal_header:
        lines.extend([
            "/*",
            " * HAL 桩状态隔离说明:",
            " * 1) 接入真实 MCU SDK 时，定义 PINBRIDGE_HAL_PROVIDED 并提供以下底层函数;",
            " * 2) 默认未对接真实驱动时，严禁伪报通过，所有桩函数返回 PINBRIDGE_ERR_NOT_IMPLEMENTED (-100);",
            " * 3) 如仅需纯软件模拟演示，请显式传入编译宏 -DPINBRIDGE_SIMULATION_ONLY。",
            " */",
            "#define PINBRIDGE_OK 0",
            "#define PINBRIDGE_TEST_PASS 0",
            "#define PINBRIDGE_TEST_FAIL 1",
            "#define PINBRIDGE_TEST_MANUAL 2",
            "#define PINBRIDGE_TEST_NOT_RUN 3",
            "#define PINBRIDGE_TEST_UNSUPPORTED 4",
            "#define PINBRIDGE_STATUS_MANUAL_CHECK PINBRIDGE_TEST_MANUAL",
            "#define PINBRIDGE_ERR_NACK (-2)",
            "#define PINBRIDGE_ERR_NOT_IMPLEMENTED (-100)",
            "",
            "#ifndef PINBRIDGE_HAL_PROVIDED",
            "#ifdef PINBRIDGE_SIMULATION_ONLY",
            "static void pinbridge_log(const char *msg) { (void)msg; }",
            "static int pinbridge_gpio_init(int pin_num, int is_output) { (void)pin_num; (void)is_output; return PINBRIDGE_OK; }",
            "static int pinbridge_gpio_read(int pin_num) { (void)pin_num; return 1; }",
            "static int pinbridge_gpio_write(int pin_num, int level) { (void)pin_num; (void)level; return PINBRIDGE_OK; }",
            "static int pinbridge_i2c_probe(const char *bus_name) { (void)bus_name; return PINBRIDGE_OK; }" if summary["i2c_buses"] else "",
            "static int pinbridge_spi_probe(int cs_pin) { (void)cs_pin; return PINBRIDGE_OK; }" if summary["spi_buses"] else "",
            "static void pinbridge_delay_ms(unsigned int ms) { (void)ms; }",
            "#else",
            "static void pinbridge_log(const char *msg) { (void)msg; }",
            "static int pinbridge_gpio_init(int pin_num, int is_output) { (void)pin_num; (void)is_output; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
            "static int pinbridge_gpio_read(int pin_num) { (void)pin_num; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
            "static int pinbridge_gpio_write(int pin_num, int level) { (void)pin_num; (void)level; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
            "static int pinbridge_i2c_probe(const char *bus_name) { (void)bus_name; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }" if summary["i2c_buses"] else "",
            "static int pinbridge_spi_probe(int cs_pin) { (void)cs_pin; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }" if summary["spi_buses"] else "",
            "static void pinbridge_delay_ms(unsigned int ms) { (void)ms; }",
            "#endif",
            "#endif",
            "",
        ])
    else:
        lines.append("")

    test_calls: list[str] = []

    excluded_pins = [
        f"{p['pin_num']}/{p['net']}"
        for p in all_signal_pins
        if p.get("exclude_from_bringup")
    ]
    if excluded_pins:
        lines.append(comment(f"已按用户确认排除自检引脚: {', '.join(excluded_pins)}"))
        lines.append("")

    for kind in ("i2c", "spi"):
        for skipped in summary[f"skipped_{kind}_buses"]:
            lines.append(comment(f"跳过 {kind.upper()} 总线 {skipped['label']}: {skipped['reason_zh']}"))
    for bus in summary["spi_buses"]:
        if bus["excluded_cs_nets"]:
            lines.append(comment(f"{bus['bus']} 跳过已排除的 SPI 片选: {', '.join(bus['excluded_cs_nets'])}"))

    if gpio_targets:
        lines.append("static int bringup_test_gpio_and_keys(void) {")
        lines.append("    int checked = 0;")
        lines.append("    int failed = 0;")
        lines.append("    int unsupported = 0;")
        lines.append("    int manual_pending = 0;")
        lines.append("    int rc = PINBRIDGE_OK;")
        for p in gpio_targets:
            net = str(p["net"])
            pin_num = str(p["pin_num"])
            ident = ident_map[(pin_num, net)]
            if p["role"] == "BUTTON":
                lines.append(f"    rc = pinbridge_gpio_init({ident}_NUM, 0); /* {net} */")
                lines.append("    if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {")
                lines.append("        unsupported += 1;")
                lines.append("    } else if (rc != PINBRIDGE_OK) {")
                lines.append("        failed += 1;")
                lines.append("    } else {")
                lines.append(f"        rc = pinbridge_gpio_read({ident}_NUM);")
                lines.append("        if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {")
                lines.append("            unsupported += 1;")
                lines.append("        } else if (rc < 0) {")
                lines.append("            failed += 1;")
                lines.append("        } else {")
                lines.append("            checked += 1;")
                lines.append("        }")
                lines.append("    }")
            else:
                from .l4_pin_constraints import is_pin_input_only

                pin_name = str(p.get("pin_name") or "")
                if is_pin_input_only(str(mcu.get("name") or ""), pin_name):
                    lines.append(f"    /* {net} ({pin_name}): input-only pin cannot drive LED output. */")
                    lines.append(f"    pinbridge_log({_c_string_literal('Input-only pin cannot drive output [MANUAL_CHECK]: ' + net)});")
                    lines.append("    manual_pending += 1;")
                else:
                    active_level = _resolve_led_active_level(p)
                    if active_level is None:
                        lines.append(f"    /* {net}: LED polarity unknown. Confirm schematic before enabling output. */")
                        lines.append(f"    pinbridge_log({_c_string_literal('LED polarity unknown [MANUAL_CHECK]: ' + net)});")
                        lines.append("    manual_pending += 1;")
                    else:
                        lines.append(f"    rc = pinbridge_gpio_init({ident}_NUM, 1); /* {net} */")
                        lines.append("    if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {")
                        lines.append("        unsupported += 1;")
                        lines.append("    } else if (rc != PINBRIDGE_OK) {")
                        lines.append("        failed += 1;")
                        lines.append("    } else {")
                        lines.append(f"        rc = pinbridge_gpio_write({ident}_NUM, {active_level});")
                        lines.append("        if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {")
                        lines.append("            unsupported += 1;")
                        lines.append("        } else if (rc != PINBRIDGE_OK) {")
                        lines.append("            failed += 1;")
                        lines.append("        } else {")
                        lines.append("            checked += 1;")
                        lines.append("        }")
                        lines.append("    }")
        lines.append(f'    pinbridge_log("GPIO/KEY bring-up checked [MANUAL_CHECK: verify {manual_target_label} physically]");')
        lines.append("    if (failed > 0) { return PINBRIDGE_TEST_FAIL; }")
        lines.append("    if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }")
        lines.append("    if (checked > 0 || manual_pending > 0) { return PINBRIDGE_STATUS_MANUAL_CHECK; }")
        lines.append("    return PINBRIDGE_TEST_NOT_RUN;")
        lines.append("}")
        lines.append("")
        test_calls.extend([
            "    stage_rc = bringup_test_gpio_and_keys();",
            "    if (stage_rc == PINBRIDGE_TEST_PASS) { passed += 1; }",
            "    else if (stage_rc == PINBRIDGE_STATUS_MANUAL_CHECK) { manual_checks += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_UNSUPPORTED) { unsupported += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_FAIL) { failed += 1; }",
        ])

    if summary["i2c_bus_count"] > 0:
        lines.append("static int bringup_test_i2c_buses(void) {")
        lines.append("    int checked = 0;")
        lines.append("    int err = 0;")
        lines.append("    int unsupported = 0;")
        lines.append("    int rc = PINBRIDGE_OK;")
        for bus_info in summary["i2c_buses"]:
            probe_target = bus_info.get("scl") or bus_info.get("sda") or bus_info["bus"]
            bus_label = str(bus_info.get("label") or bus_info["bus"])
            lines.append("    " + comment(bus_label))
            lines.append(f"    rc = pinbridge_i2c_probe({_c_string_literal(probe_target)});")
            lines.append("    if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) { unsupported += 1; }")
            lines.append("    else if (rc == PINBRIDGE_ERR_NACK) {")
            lines.append(f"        pinbridge_log({_c_string_literal('I2C probe FAIL [NACK]: ' + bus_label)});")
            lines.append("        err += 1;")
            lines.append("    } else if (rc != PINBRIDGE_OK) {")
            lines.append(f"        pinbridge_log({_c_string_literal('I2C probe FAIL [ERR]: ' + bus_label)});")
            lines.append("        err += 1;")
            lines.append("    } else { checked += 1; }")
        lines.append("    pinbridge_log(\"I2C bus bring-up checked\");")
        lines.append("    if (err > 0) { return PINBRIDGE_TEST_FAIL; }")
        lines.append("    if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }")
        lines.append("    return (checked > 0) ? PINBRIDGE_TEST_PASS : PINBRIDGE_TEST_NOT_RUN;")
        lines.append("}")
        lines.append("")
        test_calls.extend([
            "    stage_rc = bringup_test_i2c_buses();",
            "    if (stage_rc == PINBRIDGE_TEST_PASS) { passed += 1; }",
            "    else if (stage_rc == PINBRIDGE_STATUS_MANUAL_CHECK) { manual_checks += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_UNSUPPORTED) { unsupported += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_FAIL) { failed += 1; }",
        ])

    if summary["spi_bus_count"] > 0:
        lines.append("static int bringup_test_spi_devices(void) {")
        lines.append("    int checked = 0;")
        lines.append("    int err = 0;")
        lines.append("    int unsupported = 0;")
        lines.append("    int rc = PINBRIDGE_OK;")
        for bus in summary["spi_buses"]:
            targets = []
            for pin_num, net in zip(bus["cs_pin_nums"], bus["cs_nets"]):
                targets.append((f"SPI CS: {net}", ident_map[(pin_num, net)] + "_NUM"))
            if not targets:
                targets.append((f"{bus['bus']} 原图无片选，按总线默认通道触发自检", "-1"))
            for label, target in targets:
                lines.append("    " + comment(label))
                lines.append(f"    rc = pinbridge_spi_probe({target});")
                lines.append("    if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) { unsupported += 1; }")
                lines.append("    else if (rc != PINBRIDGE_OK) { err += 1; }")
                lines.append("    else { checked += 1; }")
        lines.append("    pinbridge_log(\"SPI device bring-up checked\");")
        lines.append("    if (err > 0) { return PINBRIDGE_TEST_FAIL; }")
        lines.append("    if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }")
        lines.append("    return (checked > 0) ? PINBRIDGE_TEST_PASS : PINBRIDGE_TEST_NOT_RUN;")
        lines.append("}")
        lines.append("")
        test_calls.extend([
            "    stage_rc = bringup_test_spi_devices();",
            "    if (stage_rc == PINBRIDGE_TEST_PASS) { passed += 1; }",
            "    else if (stage_rc == PINBRIDGE_STATUS_MANUAL_CHECK) { manual_checks += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_UNSUPPORTED) { unsupported += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_FAIL) { failed += 1; }",
        ])

    total_stages = len(test_calls) // 5
    lines.append("int pinbridge_bringup_run(void) {" if use_hal_header else "int main(void) {")
    lines.append("    int passed = 0;")
    lines.append("    int failed = 0;")
    lines.append("    int manual_checks = 0;")
    lines.append("    int unsupported = 0;")
    lines.append("    int stage_rc = PINBRIDGE_TEST_NOT_RUN;")
    lines.append(f"    int total_stages = {total_stages};")
    lines.append("#ifdef PINBRIDGE_SIMULATION_ONLY")
    lines.append(f"    pinbridge_log({_c_string_literal('[SIMULATION] PinBridge Bring-Up Demo: ' + mcu['name'])});")
    lines.append("#else")
    lines.append(f"    pinbridge_log({_c_string_literal('PinBridge Bring-Up Start: ' + mcu['name'])});")
    lines.append("#endif")
    lines.extend(test_calls)
    lines.append("    pinbridge_log(\"Bring-up summary: check exit code (0=PASS, 1=FAIL, 2=MANUAL, 3=NOT_RUN, 4=UNSUPPORTED)\");")
    lines.append("    if (failed > 0) {")
    lines.append("        pinbridge_log(\"Bring-up result: FAIL (at least one stage failed)\");")
    lines.append("    } else if (unsupported > 0) {")
    lines.append("        pinbridge_log(\"Bring-up result: UNSUPPORTED (HAL driver not implemented)\");")
    lines.append("    } else if (manual_checks > 0) {")
    lines.append(f'        pinbridge_log("Bring-up result: MANUAL (visual/physical confirmation required for {manual_target_label})");')
    lines.append("    } else if (total_stages <= 0) {")
    lines.append("        pinbridge_log(\"Bring-up result: NOT_RUN (no runnable test stage)\");")
    lines.append("    } else if (passed == total_stages) {")
    lines.append("        pinbridge_log(\"Bring-up result: PASS (all runnable stages passed)\");")
    lines.append("    }")
    lines.append("    pinbridge_delay_ms(10);")
    lines.append("    if (total_stages <= 0) { return PINBRIDGE_TEST_NOT_RUN; }")
    lines.append("    if (failed > 0) { return PINBRIDGE_TEST_FAIL; }")
    lines.append("    if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }")
    lines.append("    if (manual_checks > 0) { return PINBRIDGE_TEST_MANUAL; }")
    lines.append("    return (passed == total_stages) ? PINBRIDGE_TEST_PASS : PINBRIDGE_TEST_FAIL;")
    lines.append("}")
    if use_hal_header:
        lines.extend([
            "",
            "#ifndef PINBRIDGE_NO_MAIN",
            "int main(void) {",
            "    return pinbridge_bringup_run();",
            "}",
            "#endif",
        ])
    lines.append("")
    return "\n".join(lines)


def _format_part_class_summary_zh(part_summary: dict[str, Any]) -> str:
    """将立创库分类计数格式化为可读中文描述。"""
    if not part_summary:
        return "暂无统计"
    label_map = {
        "Basic Part": "基础库",
        "Extended Part": "扩展库",
    }
    ordered_keys: list[str] = [k for k in ("Basic Part", "Extended Part") if int(part_summary.get(k) or 0) > 0]
    for k, v in part_summary.items():
        if k not in label_map and int(v or 0) > 0:
            ordered_keys.append(k)
    parts: list[str] = []
    for k in ordered_keys:
        cnt = int(part_summary.get(k) or 0)
        label = label_map.get(k, str(k))
        parts.append(f"{label} {cnt} 个")
    return "、".join(parts) if parts else "暂无统计"


def _layout_report(analysis, layout_check=None, vision_info=None, section_no=None):
    check = layout_check if layout_check is not None else analysis.get("layout_check")
    if check is None and (not analysis.get("has_pcb") or analysis.get("pcb_skipped")):
        return ""
    from .llm_client import MULTIMODAL_NOT_EXECUTED_NOTICE_ZH, NON_MULTIMODAL_NOTICE_ZH

    heading = f"## {section_no}. PCB 图面排版体检与视觉复核状态" if section_no is not None else "## PCB 图面排版体检与视觉复核状态"
    lines = ["", heading, ""]
    if check and check.get("pcb_skipped"):
        return "\n".join(lines + ["无有效板图，已跳过坐标初筛与视觉复核。", ""])
    if check:
        stats = check.get("stats", {})
        counts = check["issue_counts"]
        lines.extend([
            f"- 器件 {stats.get('components', 0)}，焊盘 {stats.get('pads', 0)}，"
            f"丝印文字 {stats.get('silk_texts', 0)}，丝印线 {stats.get('silk_lines', 0)}",
            f"- 疑似重叠 {counts['overlap']} 项，丝印压盘 {counts['silkscreen_on_pad']} 项",
        ])
        for i, issue in enumerate(check["issues"], 1):
            b = issue["bbox"]
            lines.append(f"- #{i} {issue['side']} {issue['message']} "
                         f"({b['x1']:.2f}, {b['y1']:.2f}) 至 ({b['x2']:.2f}, {b['y2']:.2f}) mil")
        for warning in check.get("warnings", []):
            lines.append(f"- {warning}")
        if check.get("overview_svg"):
            lines.append(f"- 总览 `{check['overview_svg']}`")
        for crop in check.get("crops", []):
            lines.append(f"- 局部 #{crop['index']} `{crop['path']}`")
    vision = vision_info or (check or {}).get("visual_review") or analysis.get("visual_review") or {}
    executed = (check or {}).get("visual_review_executed",
                                 vision.get("visual_review_executed", vision.get("visual_reviewed")))
    if executed is not True:
        if not check:
            if vision.get("supports_vision") is True:
                lines.append("当前模型支持看图，但本次未运行排版初筛，尚未执行 AI 实图视觉复核。"
                             "请用 --pcb-view-dir 生成 SVG 后人工查看。")
            else:
                lines.append("本次未运行排版初筛，未执行 PCB 局部实图视觉复核。请用 --pcb-view-dir 生成 SVG 后人工查看。")
        elif vision.get("supports_vision") is True:
            lines.append(MULTIMODAL_NOT_EXECUTED_NOTICE_ZH)
        else:
            lines.append(NON_MULTIMODAL_NOTICE_ZH)
    return "\n".join(lines + [""])


def render_markdown_report(
    analysis: dict[str, Any],
    drc_zh: list[dict[str, Any]],
    verify_res: dict[str, Any] | None = None,
    syntax_res: dict[str, Any] | None = None,
    blocking_reasons: list[str] | None = None,
    block_category: str | None = None,
    llm_meta: dict[str, Any] | None = None,
    layout_check: dict[str, Any] | None = None,
    vision_info: dict[str, Any] | None = None,
    preserved_previous_files: list[str] | None = None,
    verification_breakdown: dict[str, Any] | None = None,
) -> str:
    """生成可读中文工程诊断与固件桥接报告（章节编号动态连续）。"""
    mcu = analysis.get("mcu")
    diag = analysis.get("diagnostics") or {}
    pcb_cons = analysis.get("pcb_consistency") or {}
    if analysis.get("pcb_skipped"):
        pcb_note = "未包含 .epcb2 板图，已跳过 PCB 图面检查"
        if not blocking_reasons:
            pcb_note = "未包含 .epcb2 板图，已正常完成原理图体检与代码生成，仅跳过 PCB 图面检查"
    elif pcb_cons.get("summary_zh"):
        pcb_note = f"已识别 {analysis.get('pcb_count', 0)} 个 PCB 文档（{pcb_cons['summary_zh']}）"
    else:
        pcb_note = f"已识别 {analysis.get('pcb_count', 0)} 个 PCB 文档"
    section_no = 1
    lines = [
        f"# PinBridge-EDA 工程分析与固件桥接报告：{analysis.get('project_name') or '未命名工程'}",
        "",
        "> **能力边界声明**：本报告中的网表覆盖率与离线 0 报错仅证明产物与当前解析的原理图网表一致，"
        "不替代原生原理图/PCB ERC/DRC、原厂数据手册物理脚号核验、PCB 走线连通性、电源载流及热设计人工签核；"
        "未联网核验原厂数据手册，待人工确认。打样与首次上电前请务必人工复核。",
        "",
        f"## {section_no}. 工程总览",
        f"- **有效器件总数**：{analysis.get('component_count', 0)}",
        f"- **电气网络总数**：{analysis.get('net_count', 0)}",
        f"- **未连接引脚数**：{analysis.get('unconnected_pin_count', 0)}",
        f"- **`.eprj3` 解析告警**：{len(analysis.get('parse_warnings') or [])}",
        f"- **PCB 图面状态**：{pcb_note}",
        f"- **立创库分布**：{_format_part_class_summary_zh(diag.get('part_class_summary') or {})}",
    ]
    if llm_meta and llm_meta.get("used"):
        model_label = str(llm_meta.get("model") or "已配置大模型")
        attempts_used = int(llm_meta.get("attempts_used") or 1)
        targets = list(llm_meta.get("generated_files") or llm_meta.get("targets") or [])
        if targets and "report" not in targets:
            lines.append(
                f"- **生成来源**：混合生成（本机模板渲染报告；大模型辅助生成 `{', '.join(targets)}`，"
                f"模型：`{model_label}`，核验 `{attempts_used}` 轮，仅供参考）"
            )
        else:
            lines.append(
                f"- **生成来源**：大模型辅助生成（模型：`{model_label}`，核验 `{attempts_used}` 轮，仅供参考）"
            )
    else:
        lines.append("- **生成来源**：本机按原理图网表提取（非大模型生成）")
    lines.append("")
    section_no += 1

    if blocking_reasons:
        if block_category == "NO_MCU_FOUND":
            lines.extend([f"## {section_no}. 固件生成跳过说明（已保留网表与 BOM 体检结果）", ""])
            lines.append("- ℹ️ 未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 `--mcu <位号>` 手动指定。")
            for reason in blocking_reasons:
                if "未检测到主控 MCU" not in reason:
                    lines.append(f"- 说明：{reason}")
        else:
            lines.extend([f"## {section_no}. 安全阻断警告（已拒绝生成误导性固件代码）", ""])
            for reason in blocking_reasons:
                lines.append(f"- ❌ {reason}")
        lines.append("")
        section_no += 1

    if mcu:
        bringup_summary = summarize_bringup_topology(analysis)
        lines.extend(
            [
                f"## {section_no}. 主控 MCU 引脚映射表",
                f"- **主控器件**：`{mcu['designator']}` (`{mcu['name']}`, `{mcu.get('footprint', '')}`, `{mcu.get('lcsc_id', '')}`)",
                f"- **已连引脚**：{mcu['connected_pins']} / {mcu['total_pins']}",
                f"- **识别总线与外设**：{bringup_summary['summary_line_zh']}",
                "",
                "| 引脚号 | 引脚名 | 功能角色 | 网络名称 | 对端器件 |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for p in mcu["pins"]:
            if p.get("net") and p.get("role") != "POWER":
                peers = ", ".join(f"{x['designator']}.{x['pin_num']}({x['name']})" for x in (p.get("peers") or [])[:4])
                lines.append(f"| {p['pin_num']} | `{p['pin_name']}` | `{p['role']}` | `{p['net']}` | {peers or '-'} |")
        lines.append("")
        section_no += 1

    lines.extend([f"## {section_no}. 电气体检与 DRC 建议", ""])
    if not drc_zh:
        lines.append("- ✅ 未发现假连接、位号冲突或 DRC 异常。")
    else:
        for item in drc_zh:
            lines.append(f"- **[{item['severity'].upper()}] `{item['code']}`**：{item['summary_zh']}")
            lines.append(f"  - 建议操作：{item['fix_hint_zh']}")
    lines.append("")
    section_no += 1

    if verify_res is not None or syntax_res is not None:
        lines.extend([f"## {section_no}. 引脚网表一致性与 C 语法检查", ""])
        if verify_res is not None:
            cov_val = verify_res.get("signal_coverage")
            if cov_val is None or verify_res.get("coverage_applicable") is False:
                cov_desc = str(verify_res.get("coverage_display") or "无可核验信号脚 (0/0)")
            else:
                cov_desc = f"信号引脚覆盖率 {cov_val * 100:.1f}%"
            lines.append(
                f"- **网表一致性校验**：`{'PASS' if verify_res['ok'] else 'FAIL'}` "
                f"（核验 {verify_res['checked_pins']} 脚，{cov_desc}）"
            )
            gpio_map = verify_res.get("gpio_mapping")
            if isinstance(gpio_map, dict) and any(gpio_map.values()):
                lines.append(
                    f"- **GPIO 派生宏核验**：已校验 `{gpio_map.get('checked', 0)}` 项 ｜ "
                    f"残缺 {gpio_map.get('incomplete', 0)} 项 ｜ 省略未核验 {gpio_map.get('omitted', 0)} 项 ｜ "
                    f"冲突 `{gpio_map.get('errors', 0)}` 项 ｜ 未映射跳过 `{gpio_map.get('skipped_unmapped', 0)}` 项"
                )
        if preserved_previous_files:
            lines.append(
                f"- **⚠️ 历史产物防误用提醒**：本次生成/校验未通过，输出目录中保留的已有文件（`{', '.join(preserved_previous_files)}`）"
                "属于上一次成功生成，请勿误当作本次结果编译或烧录。"
            )
        if syntax_res is not None:
            if not syntax_res.get("ok"):
                comp_tag = "校验失败"
            elif syntax_res.get("compiler_checked"):
                comp_tag = f"宿主编译器 `{syntax_res['compiler']}` 实测通过（仍需目标 SDK 编译）"
            else:
                comp_tag = "仅静态语法通过（未执行 C 编译器）"
            lines.append(f"- **C 语言语法检查**：`{'PASS' if syntax_res['ok'] else 'FAIL'}`（{comp_tag}）")

        bd = verification_breakdown or build_verification_breakdown(
            analysis, verify_res=verify_res, syntax_res=syntax_res,
        )
        status_label_map = {
            "pass": "通过",
            "fail": "失败",
            "manual_check": "待人工确认",
            "static_only": "仅静态检查",
            "not_applicable": "不适用",
            "not_executed": "未执行",
        }

        def _bd_label(dim: dict[str, Any]) -> str:
            return status_label_map.get(str(dim.get("status") or ""), str(dim.get("status") or "未知"))

        lines.extend([
            "",
            "### 分项验证结果",
            "",
            "| 验证维度 | 状态 | 详细证据 |",
            "| :--- | :--- | :--- |",
            f"| 网表覆盖 | `{_bd_label(bd['netlist_coverage'])}` | {bd['netlist_coverage']['display']}（MCU：`{bd['netlist_coverage']['mcu_designator'] or '-'} {bd['netlist_coverage']['mcu_name'] or ''}`） |",
            f"| GPIO 映射校验 | `{_bd_label(bd['gpio_mapping'])}` | {bd['gpio_mapping']['display']} |",
            *(
                [f"| 硬件约束初筛 (L4) | `{_bd_label(bd['hardware_constraints'])}` | {bd['hardware_constraints']['display']} |"]
                if bd.get("hardware_constraints")
                else []
            ),
            f"| 极性及外设复用 | `{_bd_label(bd['polarity_and_mux'])}` | {bd['polarity_and_mux']['display']} |",
            f"| C 语法检查 | `{_bd_label(bd['c_syntax'])}` | {bd['c_syntax']['display']} |",
            f"| 目标 SDK 构建 | `{_bd_label(bd['target_sdk_build'])}` | {bd['target_sdk_build']['display']} |",
            f"| 实板验证 | `{_bd_label(bd['hardware_validation'])}` | {bd['hardware_validation']['display']} |",
            "",
        ])
        l4 = bd.get("hardware_constraints") or {}
        for err in l4.get("errors") or []:
            lines.append(f"- **❌ L4 约束冲突（`{err['code']}`）**：{err['message_zh']}")
        for warn in l4.get("warnings") or []:
            lines.append(f"- **⚠️ L4 约束提醒（`{warn['code']}`）**：{warn['message_zh']}")
        bms = bd["bringup_mode_summary"]
        lines.append(f"- **自检运行模式**：{bms['note_zh']}")
        if bms.get("enabled_stages"):
            lines.append(f"- **已生成自检阶段**：`{', '.join(bms['enabled_stages'])}`")
        if bms.get("skipped_stages"):
            skip_desc = "；".join(f"`{s['stage']}`（{s['reason']}）" for s in bms["skipped_stages"])
            lines.append(f"- **已跳过自检阶段**：{skip_desc}")
        if bms.get("unknown_polarity_skipped"):
            lines.append(f"- **未知极性已跳过驱动**：`{', '.join(bms['unknown_polarity_skipped'])}`（请核对原理图后在引脚确认表标注极性）")
        lines.append("")
        section_no += 1

    # 嘉立创 BOM / SMT 贴片友好度摘要
    part_summary = diag.get("part_class_summary") or {}
    total_comps = sum(part_summary.values()) if part_summary else analysis.get("component_count", 0)
    basic_cnt = int(part_summary.get("Basic Part", 0))
    ext_cnt = int(part_summary.get("Extended Part", 0))
    other_cnt = max(0, total_comps - basic_cnt - ext_cnt)
    lines.extend([f"## {section_no}. 嘉立创 BOM / SMT 贴片友好度摘要", ""])
    if total_comps > 0:
        lines.append(
            f"- **立创库分布统计**：总器件 `{total_comps}` 颗 ｜ "
            f"基础库（`Basic Part`）`{basic_cnt}` 颗（{basic_cnt / total_comps * 100:.1f}%）｜ "
            f"扩展库（`Extended Part`）`{ext_cnt}` 颗（{ext_cnt / total_comps * 100:.1f}%）"
            + (f" ｜ 未标注分类 `{other_cnt}` 颗" if other_cnt else "")
        )
    else:
        lines.append("- 暂无器件物料统计。")
    if ext_cnt > 0:
        lines.append("- 💡 **SMT 省费建议**：建议将高频通用阻容或接插件优先替换为立创 SMT 基础库器件，可显著减少贴片换料费用。")

    issues = diag.get("issues") or []
    miss_fp = next((it for it in issues if it.get("code") == "MISSING_FOOTPRINT"), None)
    miss_lcsc = next((it for it in issues if it.get("code") == "MISSING_LCSC_ID"), None)
    if miss_fp:
        lines.append(f"- ⚠️ **缺封装提醒（`MISSING_FOOTPRINT`）**：{miss_fp.get('message')}")
    if miss_lcsc:
        lines.append(f"- ⚠️ **缺立创 C 码提醒（`MISSING_LCSC_ID`）**：{miss_lcsc.get('message')}")
    if not miss_fp and not miss_lcsc and total_comps > 0:
        lines.append("- ✅ 所有器件均已绑定 PCB 封装与立创 C 码，可直接进入打样/SMT 核价。")
    lines.append("")

    return "\n".join(lines) + _layout_report(analysis, layout_check, vision_info, section_no=section_no + 1)


def _generate_bringup_with_llm(
    analysis: dict[str, Any],
    stage: _FirmwareStage,
    header_text: str,
    llm_client_fn: Callable[[list[dict[str, str]]], dict[str, Any]],
    max_retries: int = 1,
) -> tuple[str, list[dict[str, Any]], bool]:
    """调用大模型生成 ANSI C 自检代码并执行真实 C 语法/编译检查与自修复，异常时回退确定性模板。"""
    rounds: list[dict[str, Any]] = []
    messages = build_bringup_source_prompt(analysis, header_text)
    fallback_text = render_bringup_test_c(analysis)
    last_code = ""

    for attempt_idx in range(1, max_retries + 2):
        try:
            resp = llm_client_fn(messages)
        except Exception as exc:  # noqa: BLE001
            rounds.append({"attempt": attempt_idx, "ok": False, "error": str(exc), "fallback": True,
                           "errors": [str(exc)], "constraint_ok": False, "constraint_errors": []})
            stage.write(fallback_text)
            return fallback_text, rounds, True

        raw_content = str(resp.get("content") or "")
        code = _extract_code_block(raw_content)
        if not code.strip():
            rounds.append(
                {
                    "attempt": attempt_idx,
                    "model": resp.get("model"),
                    "latency_ms": resp.get("latency_ms"),
                    "ok": False,
                    "error": "模型未输出有效的 bringup_test.c 代码块",
                    "errors": ["模型未输出有效的 bringup_test.c 代码块"],
                    "constraint_ok": False,
                    "constraint_errors": [],
                    "fallback": attempt_idx > max_retries,
                }
            )
            if attempt_idx <= max_retries:
                messages = [
                    *messages,
                    {"role": "assistant", "content": raw_content},
                    {"role": "user", "content": "未检测到有效 C 代码块，请输出完整的 ```c 代码块（包含 #include \"board_pins.h\" 与 int main(void)）。"},
                ]
                continue
            stage.write(fallback_text)
            return fallback_text, rounds, True

        last_code = code
        header_file, source_file = stage.write(code)
        syn_res = check_c_syntax(header_file, source_file)
        constraint_res = verify_bringup_source_constraints(code, analysis, header_text=header_text)
        combined_errors = list(syn_res.get("errors") or []) + list(constraint_res.get("errors") or [])
        passed = bool(syn_res.get("ok") and constraint_res.get("ok"))
        rounds.append(
            {
                "attempt": attempt_idx,
                "model": resp.get("model"),
                "latency_ms": resp.get("latency_ms"),
                "ok": passed,
                "errors": combined_errors,
                "constraint_ok": constraint_res["ok"],
                "constraint_errors": constraint_res["errors"],
                "compiler": syn_res.get("compiler"),
            }
        )
        if passed:
            return code, rounds, False

        if attempt_idx <= max_retries:
            err_lines = "\n".join(f"- {e}" for e in combined_errors)
            messages = [
                *messages,
                {"role": "assistant", "content": raw_content},
                {
                    "role": "user",
                    "content": f"C 语法、编译或硬件约束检查未通过，请严格遵循 ANSI C/SDCC 规范修正以下报错并重新输出完整 ```c 代码块：\n{err_lines}",
                },
            ]

    # 若重试后仍存在错误，保留模型最后一次输出供排查（若为空则退回模板）
    if last_code.strip():
        return last_code, rounds, False
    stage.write(fallback_text)
    return fallback_text, rounds, True


def generate_firmware_bundle(
    project_path: str | Path,
    out_dir: str | Path,
    allow_warnings: bool = False,
    drc_items: list[Any] | None = None,
    llm_client_fn: Callable[[list[dict[str, str]]], dict[str, Any]] | None = None,
    max_llm_retries: int = 1,
    mcu_designator: str | None = None,
    llm_model_name: str | None = None,
    llm_full_suite: bool = False,
    llm_targets: list[str] | None = None,
    board: str | None = None,
    pcb_view_dir: str | Path | None = None,
    pin_overrides: dict[str, Any] | Callable[[str], dict[str, Any] | None] | None = None,
    hal_target: str = "generic",
) -> dict[str, Any]:
    """端到端分析 .eprj3 工程，执行分级安全门禁并写出 board_pins.h、bringup_test.c 与 report.md。"""
    from .hal_adapters import SUPPORTED_HAL_TARGETS

    hal_norm = (hal_target or "generic").strip().lower()
    if hal_norm not in SUPPORTED_HAL_TARGETS:
        raise ValueError(f"不支持的 HAL 目标: {hal_target}（仅支持 {', '.join(SUPPORTED_HAL_TARGETS)}）")
    analysis = analyze_project(project_path, mcu_designator=mcu_designator, board=board)
    override_summary: dict[str, Any] = {"applied_count": 0, "stale_count": 0, "excluded_count": 0, "stale_pins": []}
    resolved_overrides = (
        pin_overrides(str(analysis.get("project_root") or project_path))
        if callable(pin_overrides)
        else pin_overrides
    )
    if resolved_overrides:
        from .pin_overrides import apply_pin_overrides_to_analysis

        analysis, override_summary = apply_pin_overrides_to_analysis(analysis, resolved_overrides)
    out_path = Path(out_dir)
    try:
        out_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FirmwareStorageError("OUTPUT_DIR_UNWRITABLE", "mkdir", "output directory", exc) from exc

    drc_zh = translate_drc_violations(drc_items=drc_items, diagnostics=analysis.get("diagnostics"))
    layout_fields = {}
    view_files = {}
    if pcb_view_dir:
        from .pcb_layout import inspect_and_render_pcb_layout

        check = inspect_and_render_pcb_layout(project_path, pcb_view_dir, board=board, model=llm_model_name)
        layout_fields["layout_check"] = check
        analysis.update(layout_fields)
        drc_zh.extend(translate_drc_violations(diagnostics=check))
        if check["overview_svg"]:
            view_files["pcb_overview"] = check["overview_svg"]
    block_category, blocking, guidance_zh = _classify_blocking_gate(analysis)

    if blocking and not (allow_warnings and block_category == "PARSE_SANITY_WARNING"):
        report_file = out_path / "report.md"
        report_text = render_markdown_report(
            analysis,
            drc_zh,
            blocking_reasons=blocking,
            block_category=block_category,
        )
        _write_output(report_file, report_text)
        return {
            "ok": False,
            "blocked": True,
            "firmware_skipped": block_category == "NO_MCU_FOUND",
            "block_category": block_category,
            "blocking_reasons": blocking,
            "guidance_zh": guidance_zh,
            "pcb_skipped": bool(analysis.get("pcb_skipped")),
            "power_on_review": analysis.get("power_on_review"),
            "analysis": analysis,
            "files": {"report": str(report_file), **view_files},
            **layout_fields,
        }

    header_file = out_path / "board_pins.h"
    source_file = out_path / "bringup_test.c"
    report_file = out_path / "report.md"
    bringup_summary = summarize_bringup_topology(analysis)

    ordered_targets: list[str] = []
    if llm_client_fn is not None:
        valid_order = ("pins", "bringup", "report")
        if llm_targets is not None:
            raw_set = {str(x).strip() for x in llm_targets if str(x).strip()}
            ordered_targets = [t for t in valid_order if t in raw_set]
            if not ordered_targets:
                raise ValueError("请至少选择 1 个要由模型生成的基础文件")
        else:
            ordered_targets = ["pins", "bringup", "report"] if llm_full_suite else ["pins"]
    target_set = set(ordered_targets)

    llm_summary: dict[str, Any] | None = None
    extra_files: dict[str, str] = {}
    trace_payload: dict[str, Any] | None = None
    generated_files: list[str] = []

    if llm_client_fn is not None:
        trace_payload = {
            "project_name": analysis.get("project_name"),
            "mcu_designator": (analysis.get("mcu") or {}).get("designator"),
            "targets": ordered_targets,
        }
        llm_summary = {
            "used": True,
            "full_suite": len(ordered_targets) == 3,
            "targets": ordered_targets,
            "generated_files": generated_files,
            "ok": True,
            "header_ok": True,
            "model": llm_model_name or "",
            "attempts_used": 0,
            "repaired_on_retry": False,
        }

    if llm_client_fn is not None and "pins" in target_set:
        llm_res = enhance_with_verification_loop(analysis, llm_client_fn, max_retries=max_llm_retries)
        raw_header_code = str(llm_res.get("header_code") or "").strip()
        if raw_header_code:
            header_text = prepend_llm_source_banner(
                raw_header_code,
                llm_model_name or "configured-llm",
                is_markdown=False,
            )
            generated_files.append("pins")
        else:
            header_text = "/* 模型未输出有效的头文件代码块，请查看 verify_trace.log 排查原因。 */\n"
        res_trace = dict(llm_res.get("trace") or {})
        if trace_payload is not None:
            trace_payload.update(res_trace)
        if llm_summary is not None:
            llm_summary["header_ok"] = bool(llm_res.get("ok"))
            llm_summary["attempts_used"] = llm_res.get("attempts_used", 0)
            llm_summary["repaired_on_retry"] = bool(res_trace.get("repaired_on_retry"))
    else:
        header_text = render_board_pins_h(analysis)

    committed_code_files: dict[str, str] = {}
    preserved_user_hal_files: list[str] = []
    use_hal_hdr = hal_norm != "generic"
    hal_header_text = ""
    hal_source_text = ""
    hal_verification: dict[str, Any] | None = None
    if use_hal_hdr:
        from .hal_adapters import (
            render_ch32_hal_c,
            render_esp32_hal_c,
            render_pinbridge_hal_h,
            render_stc51_hal_c,
            render_stm32_hal_c,
        )

        hal_header_text = render_pinbridge_hal_h(analysis)
        if hal_norm == "stm32":
            hal_source_text = render_stm32_hal_c(analysis)
        elif hal_norm == "stc51":
            hal_source_text = render_stc51_hal_c(analysis)
        elif hal_norm == "esp32":
            hal_source_text = render_esp32_hal_c(analysis)
        elif hal_norm == "ch32":
            hal_source_text = render_ch32_hal_c(analysis)
    with ExitStack() as stack:
        stage = _FirmwareStage(stack, out_path, header_text)
        stage.write()
        if use_hal_hdr and stage.directory is not None:
            (stage.directory / "pinbridge_hal.h").write_text(hal_header_text, encoding="utf-8")
        verify_res = verify_generated_header(header_text, analysis.get("mcu"))

        if llm_client_fn is not None and "pins" in target_set and not verify_res.get("ok"):
            syntax_res = {
                "ok": False,
                "verification_level": "failed",
                "compiler": None,
                "compiler_checked": False,
                "compiler_output": "",
                "errors": ["头文件网表一致性校验未通过，已停止下游 C 代码生成并保护已有正式产物"],
            }
            if llm_summary is not None and "bringup" in target_set:
                llm_summary["source_ok"] = False
                llm_summary["source_fallback"] = False
                llm_summary["source_skipped"] = True
        else:
            source_fb = False
            use_llm_source = llm_client_fn is not None and "bringup" in target_set
            if use_llm_source:
                source_text, source_rounds, source_fb = _generate_bringup_with_llm(
                    analysis, stage, header_text, llm_client_fn, max_retries=max_llm_retries,
                )
                if not source_fb:
                    source_text = prepend_llm_source_banner(
                        source_text, llm_model_name or "configured-llm", is_markdown=False,
                    )
                    generated_files.append("bringup")
                if trace_payload is not None:
                    trace_payload["source_rounds"] = source_rounds
            else:
                source_text = render_bringup_test_c(analysis, use_hal_header=use_hal_hdr)
            stage_header, stage_source = stage.write(source_text)
            syntax_res = check_c_syntax(stage_header, stage_source)
            constraint_res = verify_bringup_source_constraints(source_text, analysis, header_text=header_text)
            syntax_res["constraint_check"] = constraint_res
            if not constraint_res["ok"]:
                syntax_res["errors"] = list(syntax_res.get("errors") or []) + constraint_res["errors"]
                syntax_res["ok"] = False
                syntax_res["verification_level"] = "failed"
            if use_hal_hdr:
                from .verifier import verify_hal_source

                hal_verification = verify_hal_source(
                    hal_source_text,
                    hal_norm,
                    analysis,
                    header_text=header_text,
                    hal_header_text=hal_header_text,
                    out_dir=stage.directory,
                )
                syntax_res["hal_verification"] = hal_verification
                if not hal_verification["ok"]:
                    syntax_res["errors"] = list(syntax_res.get("errors") or []) + hal_verification["errors"]
                    syntax_res["ok"] = False
                    syntax_res["verification_level"] = "failed"
            if use_llm_source and llm_summary is not None:
                llm_summary["source_ok"] = bool(syntax_res.get("ok")) and not source_fb
                llm_summary["source_fallback"] = source_fb

        verification_level = resolve_verification_level(verify_res, syntax_res)
        verification_breakdown = build_verification_breakdown(
            analysis,
            verify_res=verify_res,
            syntax_res=syntax_res,
            bringup_summary=bringup_summary,
            hal_target=hal_norm,
            override_summary=override_summary,
        )
        if hal_verification is not None and hal_norm == "stc51" and hal_verification.get("compiler_checked"):
            verification_breakdown["target_sdk_build"]["toolchain"] = hal_verification.get("compiler")
            verification_breakdown["target_sdk_build"]["display"] = (
                "已生成 hal/stc51_hal.c 并通过宿主 sdcc -c 编译（非实物烧录/实板测试）"
            )
        preserved_previous_files: list[str] = []
        if verify_res.get("ok") and syntax_res.get("ok"):
            _commit_files_transactional(header_file, header_text, source_file, source_text)
            committed_code_files["header"] = str(header_file)
            committed_code_files["source"] = str(source_file)
            if use_hal_hdr:
                from .hal_adapters import (
                    render_ch32_makefile_example,
                    render_esp32_cmake_example,
                    render_generic_hal_c,
                    render_stm32_makefile_example,
                    write_hal_file_protected,
                )

                hal_h_file = out_path / "pinbridge_hal.h"
                _write_output(hal_h_file, hal_header_text)
                committed_code_files["hal_header"] = str(hal_h_file)

                hal_dir = out_path / "hal"
                hal_results = []
                generic_res = write_hal_file_protected(hal_dir / "generic.c", render_generic_hal_c(analysis))
                committed_code_files["hal_generic"] = generic_res["path"]
                hal_results.append(generic_res)

                if hal_norm == "stm32":
                    stm32_res = write_hal_file_protected(hal_dir / "stm32_hal.c", hal_source_text)
                    mk_res = write_hal_file_protected(
                        hal_dir / "Makefile.stm32.example",
                        render_stm32_makefile_example(analysis),
                        comment_style="make",
                    )
                    committed_code_files["hal_stm32"] = stm32_res["path"]
                    committed_code_files["hal_makefile"] = mk_res["path"]
                    hal_results.extend([stm32_res, mk_res])
                elif hal_norm == "stc51":
                    stc_res = write_hal_file_protected(hal_dir / "stc51_hal.c", hal_source_text)
                    committed_code_files["hal_stc51"] = stc_res["path"]
                    hal_results.append(stc_res)
                elif hal_norm == "esp32":
                    esp_res = write_hal_file_protected(hal_dir / "esp32_hal.c", hal_source_text)
                    cmake_res = write_hal_file_protected(
                        hal_dir / "CMakeLists.txt.esp32.example",
                        render_esp32_cmake_example(analysis),
                        comment_style="make",
                    )
                    committed_code_files["hal_esp32"] = esp_res["path"]
                    committed_code_files["hal_esp32_cmake"] = cmake_res["path"]
                    hal_results.extend([esp_res, cmake_res])
                elif hal_norm == "ch32":
                    ch32_res = write_hal_file_protected(hal_dir / "ch32_hal.c", hal_source_text)
                    committed_code_files["hal_ch32"] = ch32_res["path"]
                    ch32_mk_res = write_hal_file_protected(
                        hal_dir / "Makefile.ch32.example",
                        render_ch32_makefile_example(analysis),
                        comment_style="make",
                    )
                    committed_code_files["hal_ch32_makefile"] = ch32_mk_res["path"]
                    hal_results.extend([ch32_res, ch32_mk_res])

                for hr in hal_results:
                    if hr["preserved_user_file"]:
                        preserved_user_hal_files.append(Path(hr["written_path"]).name)
        else:
            for prev_file in (header_file, source_file):
                if prev_file.is_file():
                    preserved_previous_files.append(prev_file.name)

    if llm_client_fn is not None and "report" in target_set:
        report_rounds: list[dict[str, Any]] = []
        report_fb = False
        try:
            rep_resp = llm_client_fn(
                build_engineering_report_prompt(
                    analysis,
                    drc_zh,
                    verify_res,
                    syntax_res,
                    model_name=llm_model_name or "",
                )
            )
            rep_text = _unwrap_markdown_fence(str(rep_resp.get("content") or ""))
            if not rep_text.strip():
                raise LlmClientError("模型返回的诊断报告为空")
            resolved_rep_model = str(rep_resp.get("model") or llm_model_name or "configured-llm")
            report_text = prepend_llm_source_banner(rep_text, resolved_rep_model, is_markdown=True)
            report_text += _layout_report(analysis)
            generated_files.append("report")
            report_rounds.append(
                {
                    "attempt": 1,
                    "model": rep_resp.get("model"),
                    "latency_ms": rep_resp.get("latency_ms"),
                    "ok": True,
                }
            )
        except Exception as exc:  # noqa: BLE001
            report_fb = True
            report_text = render_markdown_report(
                analysis,
                drc_zh,
                verify_res=verify_res,
                syntax_res=syntax_res,
                llm_meta=llm_summary,
                preserved_previous_files=preserved_previous_files,
                verification_breakdown=verification_breakdown,
            )
            report_rounds.append({"attempt": 1, "ok": False, "error": str(exc), "fallback": True})

        if trace_payload is not None:
            trace_payload["report_rounds"] = report_rounds
        if llm_summary is not None:
            llm_summary["report_ok"] = not report_fb
            llm_summary["report_fallback"] = report_fb
    else:
        report_text = render_markdown_report(
            analysis,
            drc_zh,
            verify_res=verify_res,
            syntax_res=syntax_res,
            llm_meta=llm_summary,
            preserved_previous_files=preserved_previous_files,
            verification_breakdown=verification_breakdown,
        )

    if llm_summary is not None:
        ok_flags: list[bool] = []
        if "pins" in target_set:
            ok_flags.append(bool(llm_summary.get("header_ok")))
        if "bringup" in target_set:
            ok_flags.append(bool(llm_summary.get("source_ok")))
        if "report" in target_set:
            ok_flags.append(bool(llm_summary.get("report_ok")))
        llm_summary["ok"] = all(ok_flags) if ok_flags else True
        llm_summary["generated_files"] = list(generated_files)

    if trace_payload is not None:
        trace_file = out_path / "llm_trace.json"
        runtime_secrets = [
            value for name, value in os.environ.items()
            if name.upper().endswith(("_API_KEY", "_ACCESS_TOKEN", "_SECRET")) and value
        ]
        sanitized_trace = sanitize_secrets_in_obj(trace_payload, runtime_secrets)
        _write_output(trace_file, json.dumps(sanitized_trace, ensure_ascii=False, indent=2))
        extra_files["llm_trace"] = str(trace_file)

    if preserved_previous_files and "历史产物防误用提醒" not in report_text:
        report_text = (
            report_text.rstrip()
            + "\n\n> **⚠️ 历史产物防误用提醒**：本次生成/校验未通过，输出目录中保留的已有文件（`"
            + ", ".join(preserved_previous_files)
            + "`）属于上一次成功生成，请勿误当作本次结果编译或烧录。\n"
        )

    _write_output(report_file, report_text)

    llm_ok = True if llm_summary is None else llm_summary["ok"]
    guidance_zh = ""
    if preserved_previous_files:
        guidance_zh = (
            f"本次生成/校验未通过，输出目录中保留的已有文件（{', '.join(preserved_previous_files)}）"
            "属于上一次成功生成，请勿误当作本次结果编译或烧录。"
        )
    bundle: dict[str, Any] = {
        "ok": bool(verify_res["ok"] and syntax_res["ok"] and llm_ok),
        "blocked": False,
        "firmware_skipped": False,
        "block_category": None,
        "blocking_reasons": [],
        "guidance_zh": guidance_zh,
        "preserved_previous_files": preserved_previous_files,
        "preserved_user_hal_files": preserved_user_hal_files,
        "hal_target": hal_norm,
        "pcb_skipped": bool(analysis.get("pcb_skipped")),
        "verification_level": verification_level,
        "power_on_review": analysis.get("power_on_review"),
        "bringup_summary": bringup_summary,
        "verification": verify_res,
        "syntax_check": syntax_res,
        "verification_breakdown": verification_breakdown,
        "l4_constraints": verification_breakdown.get("hardware_constraints"),
        "pin_overrides_summary": override_summary,
        "analysis": analysis,
        "files": {
            **committed_code_files,
            "report": str(report_file),
            **extra_files,
            **view_files,
        },
        **layout_fields,
    }
    if llm_summary is not None:
        bundle["llm"] = llm_summary
    return bundle


def main(argv: list[str] | None = None) -> int:
    """命令行入口：生成固件桥接产物包并输出校验摘要 JSON。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="生成 board_pins.h、bringup_test.c 并执行引脚网表与语法核验")
    parser.add_argument("project_dir", help=".eprj3 工程目录或索引文件")
    parser.add_argument("--out", required=True, help="产物输出目录")
    parser.add_argument("--mcu", help="手动指定主控芯片位号（如 U1）")
    parser.add_argument("--allow-warnings", action="store_true", help="仅人工放行 MCU_UNCONNECTED_SUSPECT 解析疑虑")
    from .hal_adapters import SUPPORTED_HAL_TARGETS

    parser.add_argument("--hal", choices=SUPPORTED_HAL_TARGETS, default="generic", help="HAL 适配层输出目标（默认 generic）")
    args = parser.parse_args(argv)

    result = generate_firmware_bundle(
        args.project_dir,
        args.out,
        allow_warnings=args.allow_warnings,
        mcu_designator=args.mcu,
        hal_target=args.hal,
    )
    compact = {k: v for k, v in result.items() if k != "analysis"}
    compact["project_name"] = result["analysis"].get("project_name")
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
