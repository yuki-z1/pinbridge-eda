"""原理图改版语义 Diff 引擎：过滤坐标与 ticket 噪音，输出固件更新补丁与高亮目标。"""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.firmware_gen import render_board_pins_h
from pinbridge_eda.topology_engine import (
    build_project_topology,
    extract_mcu_pinmap,
    run_schematic_diagnostics,
)


def _load_snapshot(project_path: str | Path, board: str | None = None) -> dict[str, Any]:
    """解析工程并构建完整拓扑与分析摘要。"""
    parsed = parse_eprj3_project(project_path, board=board)
    health = parsed["project_health"]
    if health["is_orphan_index"] or not health["has_schematics"]:
        raise ValueError(f"工程缺少原理图，无法对比: {project_path}")
    topology = build_project_topology(parsed)
    mcu = extract_mcu_pinmap(topology)
    diagnostics = run_schematic_diagnostics(parsed, topology)
    analysis = {
        "project_name": topology["project_name"],
        "parse_warnings": parsed["warnings"],
        "component_count": len(topology["components"]),
        "net_count": len(topology["nets"]),
        "unconnected_pin_count": len(topology["unconnected_pins"]),
        "mcu": mcu,
        "diagnostics": diagnostics,
    }
    return {
        "parsed": parsed,
        "topology": topology,
        "analysis": analysis,
    }


def _aggregate_components_by_designator(topology: dict[str, Any]) -> dict[str, dict[str, str]]:
    """按位号聚合器件语义属性（兼容多单元器件，忽略内部 ID 与坐标）。"""
    by_des: dict[str, dict[str, str]] = {}
    for comp in (topology.get("components") or {}).values():
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        entry = by_des.setdefault(
            des,
            {
                "designator": des,
                "name": "",
                "footprint": "",
                "lcsc_id": "",
                "value": "",
            },
        )
        for field in ("name", "footprint", "lcsc_id", "value"):
            raw = (comp.get("attributes") or {}).get("Value") if field == "value" else comp.get(field)
            val = str(raw if raw is not None else "").strip()
            if val and not entry[field]:
                entry[field] = val
    return by_des


def _members(entry: dict[str, Any]) -> set[str]:
    return {f"{p.get('designator', '')}.{p.get('pin_num', '')}" for p in entry.get("pins") or []}


def _canonical_net_key(net_name: str | None, topology: dict[str, Any]) -> str | None:
    """将匿名自动网络规范化为连通引脚签名，彻底屏蔽 N$ 编号与坐标重排噪音。"""
    if not net_name:
        return None
    net_entry = (topology.get("nets") or {}).get(net_name)
    if net_entry and net_entry.get("auto"):
        members = sorted(_members(net_entry))
        return f"AUTO({','.join(members)})"
    return str(net_name)


def _canonical_peers(peers: list[dict[str, Any]] | None) -> list[tuple[str, str, str]]:
    """提取排序去重后的对端器件引脚语义签名。"""
    items = {
        (
            str(p.get("designator") or ""),
            str(p.get("pin_num") or ""),
            str(p.get("name") or ""),
        )
        for p in (peers or [])
    }
    return sorted(items)


def _pin_sort_key(pin_num: str) -> tuple[int, Any]:
    return (0, int(pin_num)) if pin_num.isdigit() else (1, pin_num)


def _diff_components(
    v1_comps: dict[str, dict[str, str]],
    v2_comps: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for des in sorted(set(v1_comps) | set(v2_comps)):
        c1 = v1_comps.get(des)
        c2 = v2_comps.get(des)
        if c1 is None and c2 is not None:
            changes.append({"designator": des, "change": "added", "after": c2})
        elif c2 is None and c1 is not None:
            changes.append({"designator": des, "change": "removed", "before": c1})
        elif c1 is not None and c2 is not None:
            field_diffs: dict[str, dict[str, str]] = {}
            for field in ("name", "footprint", "lcsc_id", "value"):
                if c1[field] != c2[field]:
                    field_diffs[field] = {"before": c1[field], "after": c2[field]}
            if field_diffs:
                changes.append(
                    {
                        "designator": des,
                        "change": "modified",
                        "fields": field_diffs,
                    }
                )
    return changes


def _collect_diff_warnings(
    v1_comps: dict[str, dict[str, str]],
    v2_comps: dict[str, dict[str, str]],
    component_changes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """检出改版中封装已变更但立创 C 码未同步更新等 SMT 隐患告警。"""
    warnings: list[dict[str, Any]] = []
    for ch in component_changes:
        if ch.get("change") != "modified":
            continue
        fields = ch.get("fields") or {}
        if "footprint" not in fields:
            continue
        des = str(ch.get("designator") or "").strip()
        fp_before = str((fields.get("footprint") or {}).get("before") or "").strip()
        fp_after = str((fields.get("footprint") or {}).get("after") or "").strip()
        c1 = v1_comps.get(des) or {}
        c2 = v2_comps.get(des) or {}
        lcsc1 = str(c1.get("lcsc_id") or "").strip()
        lcsc2 = str(c2.get("lcsc_id") or "").strip()
        if fp_before and fp_after and fp_before != fp_after and lcsc1 and lcsc1 == lcsc2:
            warnings.append(
                {
                    "code": "FOOTPRINT_LCSC_MISMATCH",
                    "severity": "warning",
                    "designator": des,
                    "footprint_before": fp_before,
                    "footprint_after": fp_after,
                    "lcsc_id": lcsc2,
                    "message": (
                        f"器件 {des} 封装由 {fp_before} 变更为 {fp_after}，"
                        f"但立创物料 C 码仍为 {lcsc2}（未同步更新），打样/SMT 贴片前请核对封装与料号一致性"
                    ),
                }
            )
    return warnings


def _diff_explicit_nets(
    v1_topo: dict[str, Any],
    v2_topo: dict[str, Any],
) -> list[dict[str, Any]]:
    v1_explicit = {
        name: entry
        for name, entry in (v1_topo.get("nets") or {}).items()
        if not entry.get("auto")
    }
    v2_explicit = {
        name: entry
        for name, entry in (v2_topo.get("nets") or {}).items()
        if not entry.get("auto")
    }
    changes: list[dict[str, Any]] = []
    for name in sorted(set(v1_explicit) ^ set(v2_explicit)):
        if name in v2_explicit:
            changes.append(
                {
                    "net": name,
                    "change": "added",
                    "pin_count": len(v2_explicit[name].get("pins") or []),
                }
            )
        else:
            changes.append(
                {
                    "net": name,
                    "change": "removed",
                    "pin_count": len(v1_explicit[name].get("pins") or []),
                }
            )
    for name in sorted(v1_explicit.keys() & v2_explicit.keys()):
        before, after = _members(v1_explicit[name]), _members(v2_explicit[name])
        if before != after:
            changes.append({"net": name, "change": "modified",
                            "added_pins": sorted(after - before), "removed_pins": sorted(before - after)})
    return changes


def _diff_auto_nets(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    def signatures(topo):
        return {_canonical_net_key(name, topo): sorted(_members(entry))
                for name, entry in topo["nets"].items() if entry.get("auto")}

    before, after = signatures(old), signatures(new)
    return [{"net": key, "change": "added" if key in after else "removed",
             "pins": after[key] if key in after else before[key]}
            for key in sorted(before.keys() ^ after.keys())]


def _diff_mcu_and_pins(
    v1_snap: dict[str, Any],
    v2_snap: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    v1_mcu = v1_snap["analysis"].get("mcu")
    v2_mcu = v2_snap["analysis"].get("mcu")

    if not v1_mcu and not v2_mcu:
        return {"replaced": False, "before": None, "after": None}, [], []

    v1_id = (v1_mcu["designator"], v1_mcu["name"], v1_mcu.get("footprint", "")) if v1_mcu else None
    v2_id = (v2_mcu["designator"], v2_mcu["name"], v2_mcu.get("footprint", "")) if v2_mcu else None
    mcu_change = {
        "replaced": v1_id != v2_id,
        "before": (
            {
                "designator": v1_mcu["designator"],
                "name": v1_mcu["name"],
                "footprint": v1_mcu.get("footprint", ""),
            }
            if v1_mcu
            else None
        ),
        "after": (
            {
                "designator": v2_mcu["designator"],
                "name": v2_mcu["name"],
                "footprint": v2_mcu.get("footprint", ""),
            }
            if v2_mcu
            else None
        ),
    }

    v1_pins = {str(p["pin_num"]): p for p in (v1_mcu or {}).get("pins", [])}
    v2_pins = {str(p["pin_num"]): p for p in (v2_mcu or {}).get("pins", [])}
    v1_topo = v1_snap["topology"]
    v2_topo = v2_snap["topology"]

    pin_changes: list[dict[str, Any]] = []
    for pin_num in sorted(set(v1_pins) | set(v2_pins), key=_pin_sort_key):
        p1 = v1_pins.get(pin_num)
        p2 = v2_pins.get(pin_num)
        if p1 is None and p2 is not None:
            if p2.get("net") is not None:
                pin_changes.append(
                    {
                        "pin_num": pin_num,
                        "pin_name": p2["pin_name"],
                        "change": "added",
                        "before_net": None,
                        "after_net": p2.get("net"),
                        "before_role": None,
                        "after_role": p2.get("role"),
                        "before_peers": [],
                        "after_peers": [f"{x['designator']}.{x['pin_num']}" for x in (p2.get("peers") or [])],
                    }
                )
            continue
        if p2 is None and p1 is not None:
            if p1.get("net") is not None:
                pin_changes.append(
                    {
                        "pin_num": pin_num,
                        "pin_name": p1["pin_name"],
                        "change": "removed",
                        "before_net": p1.get("net"),
                        "after_net": None,
                        "before_role": p1.get("role"),
                        "after_role": None,
                        "before_peers": [f"{x['designator']}.{x['pin_num']}" for x in (p1.get("peers") or [])],
                        "after_peers": [],
                    }
                )
            continue

        assert p1 is not None and p2 is not None
        net1_key = _canonical_net_key(p1.get("net"), v1_topo)
        net2_key = _canonical_net_key(p2.get("net"), v2_topo)
        peers1 = _canonical_peers(p1.get("peers"))
        peers2 = _canonical_peers(p2.get("peers"))
        role1 = p1.get("role")
        role2 = p2.get("role")

        metadata = {key: {"before": p1.get(key), "after": p2.get(key)}
                    for key in ("pin_name", "software_gpio") if p1.get(key) != p2.get(key)}
        if net1_key != net2_key:
            change_type = "net_changed"
        elif role1 != role2 or peers1 != peers2:
            change_type = "role_or_peer_changed"
        elif metadata:
            change_type = "pin_metadata_changed"
        else:
            continue

        pin_changes.append(
            {
                "pin_num": pin_num,
                "pin_name": p2["pin_name"] or p1["pin_name"],
                "change": change_type,
                **({"fields": metadata} if metadata else {}),
                "before_net": p1.get("net"),
                "after_net": p2.get("net"),
                "before_role": role1,
                "after_role": role2,
                "before_peers": [f"{d}.{pn}" for d, pn, _ in peers1],
                "after_peers": [f"{d}.{pn}" for d, pn, _ in peers2],
            }
        )

    # 检测同一显式信号网络在主控上发生的换脚（如 LED_STATUS 从 PA0 改连到 PA2）
    def _signal_map(mcu: dict[str, Any] | None, topo: dict[str, Any]) -> dict[str, dict[str, str]]:
        mapping: dict[str, dict[str, str]] = {}
        if not mcu:
            return mapping
        nets_dict = topo.get("nets") or {}
        for p in mcu.get("pins") or []:
            net = p.get("net")
            if not net or p.get("role") == "POWER":
                continue
            if (nets_dict.get(net) or {}).get("auto"):
                continue
            mapping.setdefault(
                net,
                {
                    "pin_num": str(p["pin_num"]),
                    "pin_name": str(p["pin_name"]),
                    "role": str(p["role"]),
                },
            )
        return mapping

    sig1 = _signal_map(v1_mcu, v1_topo)
    sig2 = _signal_map(v2_mcu, v2_topo)
    remapped_signals: list[dict[str, Any]] = []
    for net_name in sorted(set(sig1) & set(sig2)):
        if sig1[net_name]["pin_num"] != sig2[net_name]["pin_num"]:
            remapped_signals.append(
                {
                    "net": net_name,
                    "from_pin": sig1[net_name]["pin_num"],
                    "from_pin_name": sig1[net_name]["pin_name"],
                    "to_pin": sig2[net_name]["pin_num"],
                    "to_pin_name": sig2[net_name]["pin_name"],
                    "role": sig2[net_name]["role"],
                }
            )

    return mcu_change, pin_changes, remapped_signals


def _collect_highlight_targets(
    v2_snap: dict[str, Any],
    component_changes: list[dict[str, Any]],
    pin_changes: list[dict[str, Any]],
    remapped_signals: list[dict[str, Any]],
    net_changes: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """生成可直接传给 eda_bridge.highlight_targets 的 V2 画布高亮目标。"""
    v2_topo = v2_snap["topology"]
    v2_comps = _aggregate_components_by_designator(v2_topo)
    v2_nets = v2_topo.get("nets") or {}
    v2_mcu = v2_snap["analysis"].get("mcu")

    target_comps: set[str] = set()
    target_nets: set[str] = set()

    for ch in component_changes:
        des = ch["designator"]
        if des in v2_comps:
            target_comps.add(des)

    if (pin_changes or remapped_signals) and v2_mcu:
        target_comps.add(v2_mcu["designator"])

    for pch in pin_changes:
        after_net = pch.get("after_net")
        if after_net and after_net in v2_nets and not v2_nets[after_net].get("auto"):
            target_nets.add(after_net)
        for peer_ref in pch.get("after_peers") or []:
            des = peer_ref.split(".", 1)[0]
            if des in v2_comps:
                target_comps.add(des)

    for rmap in remapped_signals:
        net_name = rmap["net"]
        if net_name in v2_nets and not v2_nets[net_name].get("auto"):
            target_nets.add(net_name)

    for nch in net_changes:
        net_name = nch["net"]
        for pin in nch.get("pins", []):
            des = pin.rsplit(".", 1)[0]
            if des in v2_comps:
                target_comps.add(des)
        if nch["change"] != "removed" and net_name in v2_nets and not v2_nets[net_name].get("auto"):
            target_nets.add(net_name)

    return {
        "components": sorted(target_comps),
        "nets": sorted(target_nets),
    }


def diff_projects(
    v1_path: str | Path,
    v2_path: str | Path,
    v1_header_path: str | Path | None = None,
    report_only: bool = False,
    board: str | None = None,
) -> dict[str, Any]:
    """执行 V1→V2 原理图语义 Diff，过滤坐标/ticket 噪音；可选仅输出报告不生成代码补丁。"""
    v1_snap = _load_snapshot(v1_path, board)
    v2_snap = _load_snapshot(v2_path, board)

    v1_comps = _aggregate_components_by_designator(v1_snap["topology"])
    v2_comps = _aggregate_components_by_designator(v2_snap["topology"])

    component_changes = _diff_components(v1_comps, v2_comps)
    diff_warnings = _collect_diff_warnings(v1_comps, v2_comps, component_changes)
    boards = [snap["parsed"].get("selected_board") for snap in (v1_snap, v2_snap)]
    blocked = False
    if not (board or "").strip() and boards[0] != boards[1]:
        blocked = True
        diff_warnings.append({"code": "BOARD_MISMATCH", "message": f"自动选板不一致 V1={boards[0]}, V2={boards[1]}"})
    for version, snap in (("V1", v1_snap), ("V2", v2_snap)):
        analysis = snap["analysis"]
        issues = [{"code": "PARSE_WARNING", "message": str(w)} for w in analysis["parse_warnings"]]
        issues.extend(i for i in analysis["diagnostics"]["issues"]
                      if i.get("severity") == "error" or i.get("code") == "DUPLICATE_DESIGNATOR")
        for issue in issues:
            blocked = True
            diff_warnings.append({**issue, "version": version, "message": f"{version} {issue.get('message', '')}"})
    if blocked:
        diff_warnings.append({"code": "PATCH_BLOCKED", "message": "请核对选板并修复解析或电气错误后重新生成补丁。"})
    auto_changes = _diff_auto_nets(v1_snap["topology"], v2_snap["topology"])
    net_changes = _diff_explicit_nets(v1_snap["topology"], v2_snap["topology"])
    mcu_change, pin_changes, remapped_signals = _diff_mcu_and_pins(v1_snap, v2_snap)

    has_semantic_changes = bool(
        component_changes
        or mcu_change["replaced"]
        or pin_changes
        or remapped_signals
        or auto_changes
        or net_changes
    )

    v1_header = v2_header = None
    if not blocked and not report_only and (has_semantic_changes or v1_header_path is not None):
        if v1_header_path is not None:
            v1_header = Path(v1_header_path).read_text(encoding="utf-8")
        elif v1_snap["analysis"].get("mcu"):
            v1_header = render_board_pins_h(v1_snap["analysis"])
        if v2_snap["analysis"].get("mcu"):
            v2_header = render_board_pins_h(v2_snap["analysis"])

    header_patch = ""
    patch_added = 0
    patch_removed = 0
    if v1_header is not None and v2_header is not None:
        diff_lines = list(
            difflib.unified_diff(
                v1_header.splitlines(),
                v2_header.splitlines(),
                fromfile="a/board_pins.h",
                tofile="b/board_pins.h",
                lineterm="",
            )
        )
        if diff_lines:
            patch_notice = [
                "# PinBridge-EDA 自动生成的 board_pins.h 改版同步补丁",
                "# 声明：当前对比基于原理图提取的符号脚号与网络拓扑；应用补丁及打样/上电前，请对照原厂数据手册人工核验物理脚号与电气兼容性。",
            ]
            header_patch = "\n".join(patch_notice + diff_lines) + "\n"
            for line in diff_lines:
                if line.startswith("+") and not line.startswith("+++"):
                    patch_added += 1
                elif line.startswith("-") and not line.startswith("---"):
                    patch_removed += 1

    highlight_targets = _collect_highlight_targets(
        v2_snap,
        component_changes,
        pin_changes,
        remapped_signals,
        net_changes + auto_changes,
    )

    return {
        "v1_selected_board": boards[0],
        "v2_selected_board": boards[1],
        "auto_net_changes": auto_changes,
        "v1_project": v1_snap["analysis"].get("project_name") or Path(v1_path).name,
        "v2_project": v2_snap["analysis"].get("project_name") or Path(v2_path).name,
        "has_semantic_changes": has_semantic_changes,
        "summary_counts": {
            "component_changes": len(component_changes),
            "pin_changes": len(pin_changes),
            "remapped_signals": len(remapped_signals),
            "net_changes": len(net_changes) + len(auto_changes),
            "warnings": len(diff_warnings),
        },
        "mcu_change": mcu_change,
        "component_changes": component_changes,
        "warnings": diff_warnings,
        "pin_changes": pin_changes,
        "remapped_signals": remapped_signals,
        "net_changes": net_changes,
        "highlight_targets": highlight_targets,
        "report_only": bool(report_only),
        "header_patch": header_patch,
        "patch_lines_added": patch_added,
        "patch_lines_removed": patch_removed,
    }


def render_diff_markdown(diff_res: dict[str, Any]) -> str:
    """将语义 Diff 结果渲染为中文改版影响评估与固件同步报告。"""
    counts = diff_res.get("summary_counts") or {}
    diff_warnings = diff_res.get("warnings") or []
    section_no = 1
    lines = [
        f"# PinBridge-EDA 改版语义 Diff 报告：{diff_res['v1_project']} -> {diff_res['v2_project']}",
        "",
        f"## {section_no}. 变更总览",
        f"- **是否存在电气/固件语义变更**：{'是' if diff_res['has_semantic_changes'] else '否（仅坐标、ticket 或图元排布噪音）'}",
        f"- **器件增删改**：{counts.get('component_changes', 0)} 项",
        f"- **主控引脚变更**：{counts.get('pin_changes', 0)} 项",
        f"- **信号换脚重映射**：{counts.get('remapped_signals', 0)} 项",
        f"- **网络变更**：{counts.get('net_changes', 0)} 项",
    ]
    if diff_warnings:
        lines.append(f"- **对比告警**：{len(diff_warnings)} 项")
    if diff_res.get("report_only"):
        lines.append("- **输出模式**：仅报告模式（`--report-only`，未生成 `board_pins.patch` 代码补丁）")
    lines.append("")
    section_no += 1

    remapped = diff_res.get("remapped_signals") or []
    if remapped:
        lines.extend(
            [
                f"## {section_no}. 信号换脚清单",
                "",
                "| 网络名 | 角色 | V1 原引脚 | V2 新引脚 |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for item in remapped:
            lines.append(
                f"| `{item['net']}` | `{item['role']}` | Pin {item['from_pin']} (`{item['from_pin_name']}`) "
                f"| Pin {item['to_pin']} (`{item['to_pin_name']}`) |"
            )
        lines.append("")
        section_no += 1

    pin_changes = diff_res.get("pin_changes") or []
    if pin_changes:
        lines.extend(
            [
                f"## {section_no}. 主控 MCU 引脚变更明细",
                "",
                "| 引脚 | 引脚名 | 变更类型 | V1 状态 | V2 状态 |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for pch in pin_changes:
            v1_desc = f"{pch['before_net'] or '-'} ({pch['before_role'] or '-'})"
            v2_desc = f"{pch['after_net'] or '-'} ({pch['after_role'] or '-'})"
            for key, values in pch.get("fields", {}).items():
                v1_desc += f" {key}={values['before']}"
                v2_desc += f" {key}={values['after']}"
            lines.append(
                f"| {pch['pin_num']} | `{pch['pin_name']}` | `{pch['change']}` | `{v1_desc}` | `{v2_desc}` |"
            )
        lines.append("")
        section_no += 1

    comp_changes = diff_res.get("component_changes") or []
    if comp_changes:
        lines.extend(
            [
                f"## {section_no}. 器件与 BOM 属性变更",
                "",
                "| 位号 | 变更类型 | 变更详情 |",
                "| :--- | :--- | :--- |",
            ]
        )
        for cch in comp_changes:
            if cch["change"] == "modified":
                detail = "; ".join(
                    f"{k}: `{v['before']}` -> `{v['after']}`" for k, v in (cch.get("fields") or {}).items()
                )
            elif cch["change"] == "added":
                after = cch.get("after") or {}
                detail = f"新增 `{after.get('name', '')}` ({after.get('footprint', '')}, {after.get('lcsc_id', '')})"
            else:
                before = cch.get("before") or {}
                detail = f"移除 `{before.get('name', '')}` ({before.get('footprint', '')})"
            lines.append(f"| `{cch['designator']}` | `{cch['change']}` | {detail} |")
        lines.append("")
        section_no += 1

    networks = (diff_res.get("net_changes") or []) + (diff_res.get("auto_net_changes") or [])
    if networks:
        lines.extend([f"## {section_no}. 网络变更", ""])
        for change in networks:
            detail = ""
            if change["change"] == "modified":
                added = ", ".join(change["added_pins"]) or "无"
                removed = ", ".join(change["removed_pins"]) or "无"
                detail = f"（新增 {added}，移除 {removed}）"
            lines.append(f"- `{change['net']}` {change['change']}{detail}")
        lines.append("")
        section_no += 1
    if diff_warnings:
        lines.extend([f"## {section_no}. 对比告警", ""])
        for warn in diff_warnings:
            lines.append(f"- **[{str(warn.get('severity') or 'warning').upper()}] `{warn.get('code')}`**：{warn.get('message')}")
            if warn.get("code") == "FOOTPRINT_LCSC_MISMATCH":
                lines.append("  - 建议操作：在嘉立创EDA中核对目标封装对应的立创商城 C 码并同步更新器件属性。")
        lines.append("")
        section_no += 1

    ht = diff_res.get("highlight_targets") or {}
    lines.extend(
        [
            f"## {section_no}. 推荐编辑器实时高亮目标",
            f"- **器件位号**：{', '.join(ht.get('components') or []) or '无'}",
            f"- **网络名称**：{', '.join(ht.get('nets') or []) or '无'}",
            "",
        ]
    )
    section_no += 1

    patch_text = diff_res.get("header_patch") or ""
    if patch_text:
        lines.extend(
            [
                f"## {section_no}. `board_pins.h` 固件同步补丁（Unified Diff）",
                "",
                "```diff",
                patch_text.rstrip("\n"),
                "```",
                "",
            ]
        )

    return "\n".join(lines)


def write_diff_bundle(
    v1_path: str | Path,
    v2_path: str | Path,
    out_dir: str | Path,
    v1_header_path: str | Path | None = None,
    report_only: bool = False,
    board: str | None = None,
) -> dict[str, Any]:
    """执行语义 Diff 并将报告、JSON 摘要与可选 .patch 补丁写出到指定目录。"""
    diff_res = diff_projects(v1_path, v2_path, v1_header_path=v1_header_path, report_only=report_only, board=board)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    report_file = out_path / "diff_report.md"
    summary_file = out_path / "diff_summary.json"
    report_file.write_text(render_diff_markdown(diff_res), encoding="utf-8")
    summary_file.write_text(json.dumps(diff_res, ensure_ascii=False, indent=2), encoding="utf-8")

    files = {
        "report": str(report_file),
        "summary": str(summary_file),
    }
    if not report_only and diff_res.get("header_patch"):
        patch_file = out_path / "board_pins.patch"
        patch_file.write_text(diff_res["header_patch"], encoding="utf-8")
        files["patch"] = str(patch_file)

    return {
        **diff_res,
        "files": files,
    }
