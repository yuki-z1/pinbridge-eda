"""固件产物暂存与事务写入、诊断转译和生成门禁。"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import time
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import Any

from ._facade_deps import facade_function
from .topology_plan import _c_comment_text


class FirmwareStorageError(OSError):
    def __init__(self, code: str, stage: str, target: str, cause: OSError):
        self.code = code
        self.stage = stage
        self.target = target
        reason = cause.strerror or str(cause)
        if "/" in reason or "\\" in reason:
            reason = os.strerror(cause.errno) if cause.errno is not None else "I/O failure"
        super().__init__(f"{code} [{stage}] {target}: {type(cause).__name__} {reason}")


def _path_is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if hasattr(path, "is_junction"):
            return path.is_junction()
        if os.name == "nt":  # Python 3.10 / 3.11
            return path.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return False


def _is_linked_output(path: Path) -> bool:
    if _path_is_link_or_junction(path):
        return True
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    # HAL、Diff 和 PCB 直接写文件，硬链接会同步改动另一名称下的内容。
    return stat.S_ISREG(info.st_mode) and info.st_nlink > 1


def _guard_output_path(path: Path) -> None:
    path = path.absolute()
    if any(_path_is_link_or_junction(p) for p in reversed(path.parents)) or _is_linked_output(path):
        raise PermissionError("输出路径禁止使用符号链接、硬链接或目录联接")


def _guard_pcb_outputs(directory: Path, max_crops: int) -> None:
    _guard_output_path(directory)
    if directory.is_dir():
        names = ["pcb_overview.svg"]
        names.extend(f"crop_{i}_{tag}.svg" for i in range(1, max_crops + 1) for tag in ("silk", "silktext", "overlap"))
        if any(_is_linked_output(directory / name) for name in names):
            raise PermissionError("PCB 输出文件禁止使用符号链接、硬链接或目录联接")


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
                    self.stack.callback(facade_function(_cleanup_stage), tmp)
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
                    raise facade_function(FirmwareStorageError)(code, "stage", target, exc) from exc
                self.fallback = True
                self.directory = None


def _atomic_write_text(path: Path, text: str | bytes) -> None:
    """同目录临时文件原子写入文本，并在 Windows 瞬时句柄占用时短暂退避重试。"""
    _guard_output_path(path)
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
        facade_function(_atomic_write_text)(path, text)
    except OSError as exc:
        raise facade_function(FirmwareStorageError)("OUTPUT_WRITE_FAILED", "write", path.name, exc) from exc


def _commit_files_transactional(header: Path, header_text: str, source: Path, source_text: str) -> None:
    previous = {}
    for path in (header, source):
        try:
            _guard_output_path(path)
            previous[path] = path.read_bytes()
        except FileNotFoundError:
            previous[path] = None
        except OSError as exc:
            raise facade_function(FirmwareStorageError)("OUTPUT_READ_FAILED", "snapshot", path.name, exc) from exc

    facade_function(_write_output)(header, header_text)
    try:
        facade_function(_write_output)(source, source_text)
    except facade_function(FirmwareStorageError) as failure:
        try:
            if previous[header] is None:
                header.unlink(missing_ok=True)
            else:
                facade_function(_atomic_write_text)(header, previous[header])
        except OSError as exc:
            raise facade_function(FirmwareStorageError)("OUTPUT_ROLLBACK_FAILED", "rollback", header.name, exc) from failure
        raise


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
        banner = f"/* 生成来源：大模型辅助生成（模型：{_c_comment_text(model_label)}） · 仅供参考，通电与打样前请人工核对 */\n"
    return banner + body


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

    interface_advice = {
        "USBC_CC_RESISTOR_ISSUE": ("Type-C 的 CC 端接缺失、共用或阻值可疑。",
            "按端口角色核对 CC1 和 CC2 的独立端接，排查短接，并确认是否由协议芯片管理。"),
        "I2C_PULLUP_MISSING": ("I²C 信号未发现上拉至电源轨。",
            "分别核对 SCL、SDA 的上拉电源与阻值，计入模块自带上拉及总线电容。"),
        "XTAL_LOAD_CAP_ISSUE": ("无源晶振两端的负载电容配置可疑。",
            "核对两端对地电容，按晶体标称负载与寄生电容复算，并检查芯片内部电容配置。"),
        "REGULATOR_DECOUPLING_MISSING": ("稳压器输入或输出未发现对地去耦。",
            "按稳压器手册核对输入、输出电容的有效容值和 ESR，并检查就近接地回路。"),
    }
    fix_map = {
        "PCB_COMPONENT_OVERLAP_SUSPECT": "请在嘉立创 EDA 中核对同面器件丝印、焊盘和 3D 封装高度间距，确认是否存在真实物理干涉。",
        "PCB_SILKSCREEN_ON_PAD": "微调丝印位号或字符位置以避开焊盘开窗区域，避免贴片或焊接污染、丝印断字影响可读性。",
        "PCB_SILKSCREEN_OVERLAP": "移开同面互叠的丝印文字或适当缩小字号，确保贴片与焊接时位号和极性标注清晰可辨。",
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
        summary, hint = interface_advice.get(code, ("", fix_map.get(code, "请根据提示核对对应器件或网络。")))
        translated.append(
            {
                "source": "TopologyDiagnostics",
                "code": code,
                "severity": issue.get("severity", "warning"),
                "summary_zh": issue.get("message") or issue.get("message_zh") or summary,
                "fix_hint_zh": issue.get("fix_hint_zh") or hint,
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
    _, reasons, _ = facade_function(_classify_blocking_gate)(analysis)
    return reasons
