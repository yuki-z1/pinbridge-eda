"""Self-contained offline engineering report with printable, searchable views."""
from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from html import escape
from pathlib import Path
from typing import Any

from .convergence import _clean, _guard_destination, _parameters, _project, _workspace
from .firmware.storage_and_gate import _atomic_write_text, translate_drc_violations
from .check_status import CHECK_LABELS, summary_zh
from .l4_pin_constraints import build_l4_summary, evaluate_l4_pin_constraints
from .pcb_deep_rules import DEFAULT_CLEARANCE_MIL, DEFAULT_MIN_POWER_MIL
from .pcb_layout import inspect_and_render_pcb_layout
from .pinout_preview import build_pinout_preview
from .repair_brief import _safe_basename, build_repair_brief
from .sch_render import inspect_and_render_schematic
from .topology_engine import analyze_project

_DISCLAIMER = ("离线检查与 0 报错 ≠ 可直接打样通电 · 个人开源作品，非嘉立创 / EasyEDA 官方出品 · "
               "未执行实图视觉复核，不替代原厂数据手册核验与原生 ERC/DRC")
_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "img-src data:; base-uri 'none'; form-action 'none'")
_STYLE = """
*{box-sizing:border-box}
:root{color-scheme:dark;--bg:#0b1020;--surface:#111827;--line:#1f2937;--fg:#edf3ff;
 --muted:#a1b2ca;--blue:#38bdf8;--red:#ff7883;--gold:#f5ba55;--green:#42d3a3}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.65 system-ui,sans-serif}
main{max-width:1220px;margin:auto;padding:36px 4vw 80px;overflow-wrap:anywhere}
header,section,aside{margin:0 0 22px;padding:clamp(15px,3vw,32px);border:1px solid var(--line);
 border-radius:15px;background:var(--surface)}
header{border-top:3px solid var(--blue)}
h1,h2,h3,p,figure{margin:0 0 12px}h1{font-size:clamp(24px,4vw,42px);line-height:1.25}
h2{font-size:21px}h3{font-size:16px}p,figcaption,small{color:var(--muted)}
.checks{display:flex;gap:8px;flex-wrap:wrap}
.checks .PASS{background:#dcfce7;color:#14532d}
.checks .FAIL{background:#fee2e2;color:#991b1b}
.checks .SKIPPED{background:#e2e8f0;color:#334155}
.checks .UNAVAILABLE{background:#fef3c7;color:#92400e}
.checks .UNKNOWN{background:#ede9fe;color:#5b21b6}
code,.eyebrow,.badge,b{font-family:ui-monospace,monospace}
.eyebrow{letter-spacing:.13em;font-weight:bold;color:var(--blue)}
.bar{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px}
.badge,button,input{font:inherit;border:1px solid var(--line);border-radius:8px;
 background:var(--bg);color:var(--fg);padding:7px 13px;max-width:100%}
button{cursor:pointer}button[aria-pressed=true],button:hover{color:var(--blue);border-color:currentColor}
.metrics,.grid{display:grid;gap:12px;margin:18px 0;grid-template-columns:repeat(auto-fit,minmax(min(100%,135px),1fr))}
.metrics div,article{background:var(--bg);border-radius:10px;padding:15px}
.metrics b{display:block;font-size:21px}
.grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,405px),1fr))}
aside{border-left:4px solid var(--gold);color:var(--gold)}
.p0,.p0 code{color:var(--red)}.p1,.p1 code{color:var(--gold)}.pass{color:var(--green)}
article{margin:0 0 12px;color:var(--fg);border:1px solid var(--line)}
article p{margin:7px 0}article code{font-weight:bold}
figure{margin-top:15px}figcaption{padding:6px 0}
figure>svg,section>svg{display:block;width:100%;height:auto;border:1px solid var(--line);border-radius:10px}
nav{display:flex;flex-wrap:wrap;gap:8px}
.scroll{overflow:auto;margin-top:12px}
table{width:100%;text-align:left;border-collapse:collapse;font-size:14px}
th,td{border-bottom:1px solid var(--line);padding:9px;vertical-align:top;min-width:76px}
th{color:var(--muted)}td:first-child{font-family:monospace;color:var(--blue)}
tr:hover{background:var(--bg)}
@media print{
 :root{color-scheme:light;--bg:white;--surface:white;--line:#ccd3df;--fg:#101828;
  --muted:#334155;--blue:#075985;--gold:#854d0e;--red:#991b1b;--green:#065f46}
 main,header,section{margin:0;padding:0;border:none}body{font-size:10pt}
 section,aside{margin-top:16pt}button,nav,input{display:none}
 .sheet[hidden]{display:block}tr[hidden]{display:table-row}
 .scroll{overflow:visible}.grid{display:block}.metrics{grid-template-columns:repeat(3,1fr)}
 table{table-layout:fixed;font-size:8pt}td,th{padding:4pt;min-width:0}
 h1,h2,h3,figcaption{break-after:avoid}figure,tr,article,aside{break-inside:avoid}
 figure>svg,section>svg{max-height:215mm;print-color-adjust:exact}thead{display:table-header-group}
}
"""
_SCRIPT = """
document.getElementById("print").addEventListener("click", () => window.print());
const tabs = document.querySelectorAll("[data-page]");
function showPage(index) {
  tabs.forEach((tab, i) => tab.setAttribute("aria-pressed", String(i === index)));
  document.querySelectorAll(".sheet").forEach((panel, i) => panel.hidden = i !== index);
}
tabs.forEach((tab, i) => tab.addEventListener("click", () => showPage(i)));
showPage(0);
document.querySelectorAll("[data-filter]").forEach(input => {
  const rows = document.getElementById(input.dataset.filter).tBodies[0].rows;
  input.addEventListener("input", () => {
    const term = input.value.trim().toLowerCase();
    for (const row of rows) row.hidden = !row.textContent.toLowerCase().includes(term);
  });
});
"""
_TAGS = set("svg title desc g defs clipPath mask marker pattern linearGradient radialGradient stop "
            "rect circle ellipse line polyline polygon path text tspan use".split())
_ATTRS = set("id class role aria-label viewBox preserveAspectRatio x y x1 x2 y1 y2 dx dy width height "
             "cx cy r rx ry d points transform fill fill-opacity fill-rule stroke stroke-width "
             "stroke-linecap stroke-linejoin stroke-dasharray stroke-opacity opacity text-anchor "
             "dominant-baseline font-family font-size font-weight overflow clip-path clip-rule "
             "mask marker-start marker-end marker-mid offset stop-color stop-opacity href "
             "data-pin-num data-category".split())


def _h(value):
    return escape(_clean(value))


def _inline_svg(raw: str, prefix: str) -> str:
    """Allow only passive drawing primitives and local references to known IDs."""
    root = ET.fromstring(raw)
    ids = {node.get("id"): f"{prefix}-{n}" for n, node in enumerate(root.iter()) if node.get("id")}

    def sanitize(node):
        node.tag = node.tag.split("}")[-1]
        for child in list(node):
            if child.tag.split("}")[-1] in _TAGS:
                sanitize(child)
            else:
                node.remove(child)
        attrs = {}
        for key, value in node.attrib.items():
            key = key.split("}")[-1]
            if key not in _ATTRS:
                continue
            if key == "id":
                if value in ids:
                    attrs[key] = ids[value]
            elif key == "href":
                if value.startswith("#") and value[1:] in ids:
                    attrs[key] = "#" + ids[value[1:]]
            elif match := re.fullmatch(r"url\(#([^)]+)\)", value):
                if match[1] in ids:
                    attrs[key] = f"url(#{ids[match[1]]})"
            elif not re.search(r"(?i)url\s*\(|\\|://|/\*|javascript:", value):
                attrs[key] = _clean(value) if "/" in value or "pinbridge_epro2_" in value.lower() else value
        node.attrib.clear()
        node.attrib.update(attrs)
        if node.text:
            node.text = _clean(node.text)
        node.tail = None

    sanitize(root)
    if root.tag != "svg":
        raise ValueError("预览缺少 SVG 根元素")
    return ET.tostring(root, encoding="unicode")


def _table(key, title, headers, rows):
    head = "".join(f"<th>{col}</th>" for col in headers)
    body = "".join("<tr>" + "".join(f"<td>{_h(v) or '—'}</td>" for v in row) + "</tr>" for row in rows)
    return (f'<input type="search" data-filter="{key}" placeholder="检索{title}" aria-label="检索{title}">'
            f'<div class="scroll"><table id="{key}"><thead><tr>{head}</tr></thead>'
            f'<tbody>{body}</tbody></table></div>')


def _pins(preview):
    if not preview["available"]:
        return f'<p>暂无主控引脚图。{_h(preview["reason_zh"])}</p>'
    rows = ((p["pin_num"], p["pin_name"], p["net_name"], p["role_zh"], p["detail_zh"])
            for p in preview["items"])
    return (f'<p>{_h(preview["disclaimer_zh"])}</p>' + _inline_svg(preview["svg"], "pin") +
            _table("pins", "引脚或网络", ["脚号", "引脚", "网络", "角色", "同网连接"], rows))


def _bom(components):
    classes = {"Basic Part": "基础库", "Extended Part": "扩展库"}
    rows = ((c.get("designator"), c.get("name"), c.get("footprint"), c.get("lcsc_id"),
             classes.get(c.get("part_class"), "未分类"), " · ".join(c["nets"])) for c in components)
    return _table("bom", "器件、封装、C 码或网络", ["位号", "器件名 / 型号", "封装", "立创 C 码", "分类", "关联网络"], rows)


def _repairs(brief):
    if not (brief["p0_count"] or brief["p1_count"]):
        return '<p class="pass">当前静态规则下 0 项问题</p><p>仍须人工复核，不能据此直接打样通电。</p>'
    groups = []
    for level, title, key in (("p0", "P0 必改项", "p0_blockers"), ("p1", "P1 风险提前说明", "p1_warnings")):
        cards = []
        for issue in brief[key]:
            locations = list(issue.get("targets", []))
            for field, name in (("layer", "层"), ("side", "板面"), ("sheet", "图页"),
                                ("file", "文件"), ("line", "行")):
                if issue.get(field) not in (None, ""):
                    locations.append(f"{name} {issue[field]}")
            cards.append(f'<article><code>{_h(issue["code"])}</code> · {_h(" / ".join(locations)) or "工程"}'
                         f'<p>{_h(issue["message_zh"])}</p>建议 · {_h(issue["fix_hint_zh"])}</article>')
        groups.append(f'<div class="{level}"><h3>{title} · {len(cards)}</h3>{"".join(cards)}</div>')
    return '<div class="grid">' + "".join(groups) + '</div>'


def _figure(path, prefix, caption):
    svg = _inline_svg(Path(path).read_text("utf-8"), prefix)
    return f'<figure><figcaption>{_h(caption)}</figcaption>{svg}</figure>'


def _crops(crops, prefix):
    parts = [_figure(c["path"], f"{prefix}-{i}", f'局部裁剪 {i} · {c["code"]} · {c["summary"]}')
             for i, c in enumerate(crops, 1)]
    return '<div class="grid">' + "".join(parts) + '</div>' if parts else ""


def _schematics(sch):
    if not sch["sheets"]:
        return "<p>无原理图，无法生成预览。</p>"
    tabs, pages = [], []
    for page in sch["sheets"]:
        i = page["sheet_index"]
        title = f'P{i+1} · {page["title"]}'
        tabs.append(f'<button data-page="{i}">{_h(title)}</button>')
        overview = _figure(page["overview_svg"], f"sch-{i}", title)
        crops = [c for c in sch["crops"] if c["sheet_index"] == i]
        pages.append(f'<div class="sheet">{overview}{_crops(crops, f"detail-{i}")}</div>')
    return '<nav>' + "".join(tabs) + '</nav>' + "".join(pages)


def _board(pcb, limit, has_pcb, sheet_count):
    if not pcb:
        if has_pcb:
            return "<p>工程含 PCB，当前未执行 PCB 检查。</p>"
        if not sheet_count:
            return "<p>无 PCB，未执行 PCB 检查。</p>"
        return "<p>无 PCB（纯原理图工程，已跳过 PCB 检查）</p>"
    if pcb["pcb_skipped"] or not pcb.get("overview_svg"):
        return "<p>PCB 检查已跳过或未生成预览，请人工核查。</p>"
    deep = pcb["deep_check"]
    crops = (deep["crops"] + pcb["crops"])[:limit]
    return (f'<p>排版初筛 {len(pcb["issues"])} 项 · 深度体检 {len(deep["issues"])} 项 · '
            f'局部裁剪 {len(crops)} 张</p>' + _figure(pcb["overview_svg"], "pcb", "PCB 2D 总览") +
            _crops(crops, "board-detail"))


def _header(analysis, brief, l4, params, name, sheet_count):
    mcu = analysis.get("mcu") or {}
    controller = " ".join(filter(None, (mcu.get("designator"), mcu.get("name")))) or "未识别"
    board = "无 PCB" if not analysis["has_pcb"] else "已跳过" if analysis["pcb_skipped"] else "有 PCB"
    state = {"blocked": ("p0", "需返工"), "warning_only": ("p1", "有风险项"),
             "pass": ("pass", "静态问题清零")}[brief["status"]]
    metrics = [("器件", analysis["component_count"], ""), ("网络", analysis["net_count"], ""),
               ("原理图页数", sheet_count, ""), ("PCB", board, ""),
               ("P0 必改", brief["p0_count"], "p0"), ("P1 风险", brief["p1_count"], "p1")]
    cards = "".join(f'<div><small>{title}</small><b class="{css}">{_h(v)}</b></div>' for title, v, css in metrics)
    limits = " · ".join(f"{key} {value:g} mil" if value is not None else f"{key} 关闭"
                        for key, value in params.items())
    badges = "".join(f'<span class="badge {state_name}">{CHECK_LABELS[key]} · {state_name}</span>'
                     for key, state_name in brief["check_statuses"].items())
    fp = brief.get("evidence_fingerprint")
    cov = brief.get("parse_coverage")
    parts = []
    if (isinstance(fp, dict) and isinstance(fp.get("project_digest"), str)
            and fp["project_digest"] and isinstance(fp.get("file_count"), int)):
        parts.append(f"证据指纹 sha256:{fp['project_digest'][:12]}（{fp['file_count']} 个文件）")
    if isinstance(cov, dict) and isinstance(cov.get("coverage_ratio"), (float, int)):
        parts.append(f"解析覆盖率 {cov['coverage_ratio']:.1%}")
        types = cov.get("unhandled_record_types")
        if (cov.get("has_unhandled_records") and isinstance(types, list)
                and all(isinstance(t, str) for t in types)
                and isinstance(cov.get("unhandled_record_count"), int)
                and isinstance(cov.get("unrecognized_embedded_docs"), int)):
            parts.append(f"能力边界：未处理记录 {cov['unhandled_record_count']} 条"
                         f"（{'、'.join(types)}），未识别内嵌文档 {cov['unrecognized_embedded_docs']} 个")
    info = f"<p>{_h(' · '.join(parts))}</p>" if parts else ""
    return f"""<header>
{info}
<div class="bar"><span class="eyebrow">PINBRIDGE / 离线硬件签核报告</span>
<button id="print">打印 / 导出 PDF</button></div>
<h1>{_h(name)}</h1>
<div class="bar"><span>主控 · {_h(controller)}</span>
<span class="badge {state[0]}">{state[1]} · {brief["status"]}</span></div>
<p><strong>{_h(summary_zh(brief))}</strong></p><div class="checks">{badges}</div>
<div class="metrics">{cards}</div>
<p>固件草稿 · ready_for_firmware = {str(brief["ready_for_firmware"]).lower()}　/　L4 规则
{_h(l4["profile_id"]) or '无匹配'} · 已查 {l4["checked_pins"]} 脚 · 错误 {l4["error_count"]} · 告警 {l4["warning_count"]}</p>
<small>{limits}</small></header>"""


def build_html_report(project_path, *, board=None, mcu_designator=None,
                      min_power_mil=DEFAULT_MIN_POWER_MIL, min_signal_mil=None,
                      clearance_mil=DEFAULT_CLEARANCE_MIL, max_sch_crops=6,
                      max_pcb_crops=6) -> dict[str, Any]:
    """Render all views while the source package and temporary files are alive."""
    params = _parameters(min_power_mil, min_signal_mil, clearance_mil)
    if any(type(n) is not int or n < 0 for n in (max_sch_crops, max_pcb_crops)):
        raise ValueError("裁剪数量必须是非负整数")
    with _project(Path(project_path)) as project, _workspace() as stage:
        analysis = analyze_project(project, board=board, mcu_designator=mcu_designator,
                                   include_layout_preview=True, include_review_summary=True)
        l4 = evaluate_l4_pin_constraints(analysis.get("mcu"))
        analysis["l4_constraints"] = l4
        analysis["drc_zh"] = translate_drc_violations(diagnostics=analysis["diagnostics"])
        sch = inspect_and_render_schematic(project, stage / "sch", board=board, max_crops=max_sch_crops)
        pcb = None
        if analysis["has_pcb"] and not analysis["pcb_skipped"]:
            pcb = inspect_and_render_pcb_layout(project, stage / "pcb", board=board,
                                                max_crops=max_pcb_crops, analysis=analysis, **params)
        brief = build_repair_brief(analysis, layout_check=pcb)
        name = _clean(_safe_basename(analysis["project_name"]))
        header = _header(analysis, brief, build_l4_summary(l4), params, name, sch["sheet_count"])
        document = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{_CSP}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_h(name)} · 离线硬件签核报告</title><style>{_STYLE}</style></head>
<body><main>{header}
<aside>{_DISCLAIMER}</aside>
<section><h2>01　P0 / P1 返工单</h2>{_repairs(brief)}</section>
<section><h2>02　原理图 SVG 预览</h2>{_schematics(sch)}</section>
<section><h2>03　PCB 2D 总览与局部异常</h2>{_board(pcb, max_pcb_crops, analysis["has_pcb"], sch["sheet_count"])}</section>
<section><h2>04　主控引脚连接图</h2>{_pins(build_pinout_preview(analysis))}</section>
<section><h2>05　BOM 器件表</h2>{_bom(analysis["components"])}</section>
</main><script>{_SCRIPT}</script></body></html>
"""
    return dict(ok=True, project_name=name, html=document, bytes=len(document.encode("utf-8")),
                has_pcb=analysis["has_pcb"], sheet_count=sch["sheet_count"],
                p0_count=brief["p0_count"], p1_count=brief["p1_count"], status=brief["status"],
                component_count=analysis["component_count"], net_count=analysis["net_count"],
                evidence_fingerprint=brief.get("evidence_fingerprint"), parse_coverage=brief.get("parse_coverage"),
                check_statuses=brief["check_statuses"],
                all_requested_checks_passed=brief["all_requested_checks_passed"],
                disclaimer_zh=_DISCLAIMER, visual_review_executed=False)


def write_html_report(project_path, out_file, **kwargs) -> dict[str, Any]:
    source, target = Path(project_path).resolve(), Path(out_file)
    _guard_destination(target)
    root = source if source.is_dir() else source.parent
    if target.resolve().is_relative_to(root):
        raise PermissionError("请将签核报告输出到原工程目录外")
    result = build_html_report(project_path, **kwargs)
    raw = result.pop("html").encode("utf-8")
    _atomic_write_text(target, raw)
    return dict(result, out_file_name=_clean(target.name), sha256=hashlib.sha256(raw).hexdigest())
