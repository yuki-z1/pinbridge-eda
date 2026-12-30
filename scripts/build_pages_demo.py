"""Build site/index.html from public fixtures. Python 3.10+, no network."""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
REPO = "https://github.com/yuki-z1/pinbridge-eda"
sys.path.insert(0, str(ROOT / "src"))
sys.dont_write_bytecode = True

from pinbridge_eda import hal_adapters
from pinbridge_eda.convergence import _workspace, render_convergence_svg
from pinbridge_eda.diff_engine import diff_projects
from pinbridge_eda.firmware_gen import generate_firmware_bundle
from pinbridge_eda.l4_pin_constraints import list_supported_l4_profiles
from pinbridge_eda.mcp_server import handle_rpc_request
from pinbridge_eda.pcb_layout import inspect_and_render_pcb_layout
from pinbridge_eda.pinout_preview import PINOUT_DISCLAIMER_ZH, build_pinout_preview
from pinbridge_eda.repair_brief import build_repair_brief
from pinbridge_eda.sch_layout_rules import check_schematic_layout
from pinbridge_eda.topology_engine import analyze_project


def read(path):
    return Path(path).read_text(encoding="utf-8")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def table(headers, rows, name=""):
    head = "".join(f"<th>{escape(s)}</th>" for s in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{escape(str(s))}</td>" for s in row)
        body.append(f"<tr>{cells}</tr>")
    return (f'<div class="scroll"><table class="{name}"><thead><tr>{head}</tr></thead>'
            '<tbody>\n' + "\n".join(body) + '</tbody></table></div>')


def code(text, name):
    return f'<pre id="{name}" tabindex="0">{escape(text, quote=False)}</pre>'


def copy_button(name, label="复制"):
    return f'<button class="copy" data-copy="{name}">{label}</button>'


def title(text, aside=""):
    return f'<div class="title"><h2>{text}</h2>{aside}</div>'


def schematic(pins):
    """Logical fan-out, not a physical pinout."""
    legs = "".join(f'<rect x="{205+i*10}" y="50" width="5" height="22" rx="1"/>'
                   for i in range(12))
    sides = "".join(f'<g transform="rotate({a} 262 132)">{legs}</g>'
                    for a in range(0, 360, 90))
    traces = []
    colors = {"SPI": "#64bfff", "I2C": "#ffbf79", "SWD": "#c2a0ff",
              "UART": "#fc99b4", "RESET_BOOT": "#a6b7ca"}
    for n, pin in enumerate(pins):
        i = n % 7
        y, end = 27 + 35*i, 87 + 15*i
        mirror = "translate(524 0) scale(-1 1)" if n >= 7 else ""
        x, align = (405, "start") if n >= 7 else (119, "end")
        turn = 155 + 4*min(i, 6-i)
        color = colors.get(pin["role"], "#59e6c0")
        traces.append(f'''<g color="{color}">
<text x="{x}" y="{y+5}" text-anchor="{align}" fill="currentColor">{escape(pin["net"])}</text>
<g transform="{mirror}" stroke="currentColor" stroke-width="1.6">
<path d="M131 {y} H{turn} L{turn+29} {end} H198" opacity=".75" fill="none"/>
<circle cx="131" cy="{y}" r="3.2" fill="#0a1421"/><circle cx="189" cy="{end}" r="2.5" fill="currentColor"/>
</g></g>''')
    return f'''<svg viewBox="0 0 524 264" class="chip" role="img" aria-label="14 路信号逻辑示意，非封装脚位图">
<g fill="#577082">{sides}</g>{"".join(traces)}
<rect x="195" y="65" width="134" height="134" rx="8" fill="#192a3d" stroke="#678295"/>
<rect x="201" y="71" width="122" height="122" rx="5" fill="none" stroke="#101c27"/>
<circle cx="212" cy="82" r="3" fill="#8c9fb2"/>
<g text-anchor="middle"><text x="262" y="117" fill="#5fe7c2" font-size="16">U1</text>
<text x="262" y="142" fill="#e6f3ff" font-size="18" font-weight="bold">STM32</text>
<text x="262" y="162" fill="#9daebe" font-size="12">LQFP-48</text></g></svg>'''


def matrix(result):
    labels = {"netlist_coverage": "网表覆盖", "gpio_mapping": "GPIO 映射",
              "hardware_constraints": "硬件约束 L4", "polarity_and_mux": "极性与复用",
              "c_syntax": "C 语法检查", "target_sdk_build": "目标 SDK 构建",
              "hardware_validation": "实板验证"}
    statuses = {"pass": "通过", "manual_check": "待确认", "not_executed": "未执行", "static": "静态通过"}
    rows = []
    for key, label in labels.items():
        item = result["verification_breakdown"][key]
        status, detail = item["status"], item["display"]
        if key == "c_syntax":
            # Publish the common static checks independent of host CC availability.
            require(status in ("pass", "static_only"), "C checks failed")
            status, detail = "static", "仅列静态检查，不计入目标编译"
        elif key == "hardware_constraints":
            detail = item["summary_zh"]
        rows.append(f'<tr><td>{label}</td><td class="{status}">'
                    f'{statuses[status]}</td><td>{escape(detail)}</td></tr>')
    return '<table class="matrix"><tbody>\n' + "\n".join(rows) + '</tbody></table>'


def hal_panel(analysis):
    controls, previews = [], []
    for target in ("generic", "stm32", "ch32", "stc51", "esp32"):
        source = getattr(hal_adapters, f"render_{target}_hal_c")(analysis)
        active = target == "generic"
        controls.append(f'<button data-view="{target}" aria-pressed="{str(active).lower()}">{target}</button>')
        previews.append(f'<div id="{target}" {"" if active else "hidden"}>'
                        f'<div class="row"><samp>{target}_hal.c</samp>{copy_button(target+"-c", "复制代码")}</div>'
                        f'{code(source, target+"-c")}</div>')
    return f'''<article class="switcher hal" id="hal">{title("HAL 代码预览", "<small>05 / C</small>")}
<div class="options">{"".join(controls)}</div>
<p>同一份 STM32 网表生成的适配草稿。异构后端可能跳过不匹配的引脚，需按实际芯片重新生成。通用桩默认返回未实现。</p>
{"".join(previews)}</article>'''


def mcp_panel():
    config = read(ROOT / "extensions/easyeda-pro/mcp_config.template.json").strip()
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    response = handle_rpc_request(request)
    tools = response["result"]["tools"]
    return f'''<article id="mcp">{title("MCP 接入", copy_button("config", "复制 MCP 配置 JSON"))}
<p>将占位符替换为本机 Python 可执行文件和仓库根目录。Windows 路径可用正斜杠。</p>
{code(config, "config")}
<details><summary>tools/list · 查看 {len(tools)} 个工具的 JSON-RPC 请求与响应</summary>
{code(json.dumps(request), "request")}{code(json.dumps(response, ensure_ascii=False, indent=2), "response")}
</details></article>'''


def cross_chip_samples(tmp):
    rows = []
    esp_analysis = None
    for sample, target in (("05_riscv_ch32v203_board", "ch32"), ("06_esp32_strapping_demo", "esp32")):
        result = generate_firmware_bundle(EXAMPLES / sample, tmp / sample, hal_target=target)
        require(result["ok"], f"{sample} failed to generate")
        verification = result["verification"]
        l4 = result["l4_constraints"]
        findings = l4["errors"] + l4["warnings"]
        summary = f'冲突 {len(l4["errors"])} · 提醒 {len(l4["warnings"])}'
        if findings:
            summary += " · " + "、".join(item["pin_name"] for item in findings)
        hal_file = Path(result["files"][f"hal_{target}"])
        require(hal_file.is_file() and hal_file.name == f"{target}_hal.c", f"{sample} missing HAL source")
        hal = f"已生成 {hal_file.name}"
        if target == "esp32":
            esp_analysis = result["analysis"]
            source = read(hal_file)
            require(re.search(r'\{\s*PIN_KEY_USER_NUM,\s*GPIO_NUM_34,\s*0,\s*"KEY_USER"\s*\}', source)
                    and "if (is_output && !entry->can_output) { return PINBRIDGE_ERR_INVALID_PIN; }" in source
                    and "if (!entry->can_output) { return PINBRIDGE_ERR_INVALID_PIN; }" in source,
                    "GPIO34 output guard missing from esp32_hal.c")
            hal = "esp32_hal.c · GPIO34 纯输入，can_output=0，拒绝输出初始化与写电平"
        rows.append((sample, result["analysis"]["mcu"]["name"], verification["coverage_display"],
                     l4["profile_id"], summary, hal))
    panel = f'''<article>{title("跨芯片样例 · L4 硬件约束")}
<p class="warning"><strong>纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电</strong></p>
{table(["公开样例", "主控", "信号脚覆盖", "L4 规则集", "初筛结果", "HAL 草稿"], rows, "samples")}
<p>样例 06 的 Strapping 提醒需人工复核启动采样电平。覆盖率仅反映网表一致性，未执行实板测试。</p></article>'''
    return panel, esp_analysis


def pinout_showcase(stm_analysis, esp_analysis):
    buttons, views = [], []
    for key, analysis in (("stm32", stm_analysis), ("esp32", esp_analysis)):
        preview = build_pinout_preview(analysis)
        require(preview["available"], preview["reason_zh"])
        pressed = "true" if key == "stm32" else "false"
        buttons.append(f'<button data-view="pinout-{key}" aria-pressed="{pressed}">'
                       f'{escape(analysis["mcu"]["name"])}</button>')
        stats = preview["stats"]
        chips = "".join(f"<span>{label} {stats[field]}</span>" for field, label in (
            ("total_signals", "已连信号"), ("peripheral_count", "外设 / GPIO"),
            ("bus_count", "总线"), ("protected_count", "专用保护"), ("l4_risk_count", "提醒 / 风险")))
        rows = []
        for pin in preview["items"]:
            fields = {"name": f'{pin["pin_num"]} · {pin["pin_name"]} · {pin["net_name"]}',
                      "behavior": pin["behavior_zh"], "detail": pin["detail_zh"],
                      "macro": pin["macro_hint"], "action": pin["action_hint_zh"]}
            attrs = " ".join(f'data-{k}="{escape(v)}"' for k, v in fields.items())
            rows.append(f'<li data-pin="{escape(pin["pin_num"])}" {attrs}></li>')
        views.append(f'''<div class="pinout-view" id="pinout-{key}"{" hidden" if key == "esp32" else ""}>
<div class="pinout-stats">{chips}</div>
<div class="pinout-grid"><div class="scroll">{svg_markup(preview["svg"])}</div>
<div class="pinout-detail inset" aria-live="polite">
<samp data-field="name"></samp><strong data-field="behavior"></strong><p data-field="detail"></p>
<code data-field="macro"></code><p data-field="action"></p></div></div>
<ul hidden>{"".join(rows)}</ul></div>''')
    return f'''<article class="switcher pinout-showcase" id="pinout-showcase">
{title("主控引脚-外设连接预演", "<small>点击引脚或按回车、空格查看接线</small>")}
<p class="warning">{escape(PINOUT_DISCLAIMER_ZH)}</p>
<div class="options">{"".join(buttons)}</div>{"".join(views)}</article>'''


def normal_board(tmp):
    sample = "01_normal_stm32_board"
    result = generate_firmware_bundle(EXAMPLES / sample, tmp / "normal")
    require(result["ok"] and result["verification"]["signal_coverage"] == 1, "Normal fixture failed")
    a = result["analysis"]
    mcu = a["mcu"]
    pins = [p for p in mcu["pins"] if p["net"] and p["role"] != "POWER"]
    require(len(pins) == result["verification"]["checked_pins"] == 14, "Pin count changed")
    require(a["diagnostics"]["issue_count"] == 0, "Unexpected diagnostic")
    cross_panel, esp_analysis = cross_chip_samples(tmp)
    rows = [(p["pin_num"], p["pin_name"], p["net"], p["role"],
             "GPIO" if p["software_gpio"] else "专用") for p in pins]
    return f'''<article class="hero split"><div>
<div class="eyebrow"><i></i> 网表一致 <span> / {sample}</span></div>
<h1>{escape(mcu["name"])}</h1>
<div class="stats"><div><b>14/14</b>信号脚覆盖</div><div><b>{a["component_count"]}</b>器件</div>
<div><b>{a["net_count"]}</b>网络</div><div><b>{a["diagnostics"]["issue_count"]}</b>诊断项</div></div>
<p class="warning">草稿可生成 ≠ 硬件可安全通电。请人工核验数据手册与供电设计。</p>
<div class="actions"><a class="primary" href="#hal">查看 HAL 代码 ↓</a>{copy_button("config","复制 MCP 配置")}</div>
</div><div class="diagram">{schematic(pins)}<small>信号逻辑示意 · 非物理脚位图</small></div></article>
{pinout_showcase(a, esp_analysis)}
<div class="split"><article>{title("信号脚映射", "<small>U1 · LQFP-48</small>")}
{table(["脚号","引脚","网络","功能","类型"], rows, "pins")}
<p>专用脚仅保留网表锚点，不执行 GPIO 操作。电源脚与未连接脚不计入覆盖率。</p></article>
<article>{title("分项可信度矩阵", "<small>GENERIC · 07</small>")}{matrix(result)}
<p>此板未含 PCB，未执行原生 ERC / DRC。未联网核验原厂数据手册，待人工确认。</p></article></div>
{cross_panel}{hal_panel(a)}{mcp_panel()}'''


def repair_panel(fault, pcb):
    buttons, views = [], []
    for key, label, sample, brief in (
        ("02", "原理图故障", "02_faulty_diagnostics_board", fault),
        ("04", "PCB 间距", "04_pcb_layout_demo", pcb),
    ):
        require(brief["status"] == "blocked" and brief["p1_count"], "Review repair fixture " + key)
        buttons.append(f'<button data-view="brief-{key}" aria-pressed="{str(key == "02").lower()}">'
                       f'{key} · {label}</button>')
        columns = []
        for level, heading, items in (("P0", "必改项", brief["p0_blockers"]),
                                      ("P1", "风险提前说明", brief["p1_warnings"])):
            rows = "".join(f'<li><samp>{escape(i["code"])}</samp><div>{escape(i["message_zh"])}</div></li>'
                           for i in items)
            columns.append(f'<div class="inset"><h3><span class="tag {level}">{level} · {len(items)}</span>'
                           f'{heading}</h3><ul>{rows}</ul></div>')
        target = "prompt-" + key
        views.append(f'''<div id="brief-{key}"{" hidden" if key == "04" else ""}>
<p><span class="tag P0">{escape(brief["status"])}</span><samp>{sample}</samp></p>
<div class="split">{"".join(columns)}</div>
<div class="row"><h3>脱敏 Markdown · prompt_markdown</h3>{copy_button(target, "复制返工单")}</div>
{code(brief["prompt_markdown"], target)}
<p class="warning">{escape(brief["disclaimer_zh"])}</p></div>''')
    return f'''<article class="switcher repair" id="repair-brief">
{title("上游画板返工单", "<samp>repair_brief</samp>")}
<div class="options">{"".join(buttons)}</div>{"".join(views)}</article>'''


def trio_convergence():
    # Published counts only. No source project or per-issue identities are embedded.
    rounds = (("04 初版布线", 3, 1), ("04r1 改焊环回归", 1, 1),
              ("04r3 修复间距", 0, 0), ("05 终版签核", 0, 0))
    rows = [dict(label=label, p0_count=p0, p1_count=p1, total_issues=p0 + p1)
            for label, p0, p1 in rounds]
    svg = render_convergence_svg({"snapshots": rows, "transitions": []}, standalone=False)
    counts = table(["轮次", "改版", "P0", "P1"],
                   [(f"R{i}", label, str(p0), str(p1)) for i, (label, p0, p1) in enumerate(rounds, 1)],
                   "trio-rounds")
    return f"""<article class="trio">
{title("TRIO 多轮返工收敛实证", "<samp>pinbridge convergence</samp>")}
<p>v0.3.1 补齐封装 layerId=12 定位孔检测后，第 1 轮命中 3 处穿孔 P0 与 1 处焊环 P1。第 2 轮改焊环后留存 1 项间距 P0 与 1 项 P1。第 3 轮修复后，P0 与 P1 连续两轮为 0。</p>
<div class="scroll">{svg}</div>{counts}
<p>仅展示四轮脱敏静态计数（含 v0.3.1 封装 layerId=12 孔检复测）。签核前仍需人工复核电气设计和原生 ERC/DRC。</p></article>"""


def faulty_board(tmp, pcb_brief):
    sample = "02_faulty_diagnostics_board"
    result = generate_firmware_bundle(EXAMPLES / sample, tmp / "fault")
    require(result["blocked"] and set(result["files"]) == {"report"}, "Fault gate failed")
    report = read(result["files"]["report"])
    warning = result["analysis"]["parse_warnings"][0]
    reasons = "".join(f"<li>{escape(reason)}</li>" for reason in result["blocking_reasons"])
    return f'''<article class="danger"><samp>{sample}</samp><h1>安全门禁已阻断</h1>
<strong>仅输出 report.md · 未生成固件 · 严禁通电</strong><ul>{reasons}</ul></article>
{repair_panel(build_repair_brief(result["analysis"]), pcb_brief)}
{trio_convergence()}
<article>{title("先修这三处")}
<ol><li><b>恢复损坏的图纸记录</b><p>检查 {escape(Path(warning["file"]).name)} 第 {warning["line"]} 行。先备份，再从完好的工程重新导出，别直接删行。</p></li>
<li><b>核对电源标签的大小写</b><p>确认 VCC_3V3 和 Vcc_3V3 应属于同一条电源网后，统一拼写，再高亮检查每个供电脚。</p></li>
<li><b>给两个 R1 分别编号</b><p>重新标注位号，同步检查 BOM 和板图。再核对 UART_TX 与 URAT_TX、LED_ORPHAN 悬空点和 TP_BAD 封装。</p></li></ol>
<p>重新运行体检，补齐简化符号并复核电气连接。门禁解除后仍需人工复核。</p>
<details open><summary>完整阻断报告 · report.md</summary>{code(report,"report")}</details></article>'''


def revision():
    folder = EXAMPLES / "03_revision_v1_v2"
    diff = diff_projects(folder / "v1", folder / "v2")
    counts = diff["summary_counts"]
    buckets = [("高风险换脚", "high_risk_remaps"), ("料号失配", "lcsc_mismatches"),
               ("立创 C 码变更", "lcsc_changes"), ("封装变更", "footprint_changes"),
               ("阻容值变更", "passive_value_changes"), ("已忽略平移", "ignored_movements")]
    cards = "".join(f'<div><dt>{label}</dt><dd>{counts[key]}</dd></div>' for label, key in buckets)
    move, = diff["remapped_signals"]
    alert, = diff["warnings"]
    extra, = [c for c in diff["component_changes"] if c["change"] == "added"]
    net, = [n for n in diff["net_changes"] if n["change"] == "added"]
    patch = []
    for line in diff["header_patch"].splitlines():
        style = {"+": "add", "-": "del", "@": "hunk"}.get(line[:1], "")
        patch.append(f'<span class="{style}">{escape(line, quote=False)}</span>')
    lines = "\n".join(patch)
    return f'''<article><samp>{folder.name}</samp><h1>V1 → V2 硬件改版</h1>
<div class="split"><div class="inset"><small>原图变化 / 已过滤</small>
<h2>坐标平移 (+240, +240)</h2>记录 ticket 整体偏移 +5000。两项都不改变电气连接。</div>
<div class="inset"><small>语义变化 / 保留</small>
<h2 class="pass">{escape(move["net"])} · {escape(move["from_pin_name"])} → {escape(move["to_pin_name"])}</h2>
U1.{move["from_pin"]} → U1.{move["to_pin"]}，新增 {escape(net["net"])} 和 {escape(extra["designator"])} 上拉电阻。</div></div>
<h2>Diff 六桶统计</h2>
<dl class="buckets">{cards}</dl>
<div class="caution"><b>{escape(alert["code"])}</b><br>{escape(alert["message"])}</div></article>
<article>{title("Unified Diff",f'<samp>+{diff["patch_lines_added"]} / −{diff["patch_lines_removed"]}</samp>')}
<p>board_pins.patch · 仅供审阅，请勿直接用于打样或上电。</p>
<pre class="patch" tabindex="0">{lines}</pre></article>'''


def svg_markup(markup):
    # Only the local renderer supplies markup. Strip the XML declaration and namespace.
    image = re.sub(r"^\s*<\?xml[^>]*\?>", "", markup).strip().replace(' xmlns="http://www.w3.org/2000/svg"', "")
    image = re.sub(r"""\s+id=(?:"[^"]*"|'[^']*')""", "", image)
    require(image.startswith("<svg ") and not re.search(
        r"(?i)<script|\b(?:xmlns|on\w+|href|src|id)\s*=|url\s*\(", image), "Unsafe SVG")
    return image


def svg(path):
    return svg_markup(read(path))


def deep_panel(deep):
    rules = [
        ("CLEARANCE_RISK", "异网间距 · 可配 4.5 / 4.0 mil", "P0"),
        ("UNROUTED_NET", "同网断路飞线", "P0"),
        ("NPTH_COPPER_INTRUSION", "NPTH 圆孔 / 槽孔（含第 12 层无网络 FILL）· 侵入 / 过近", "P0 / P1"),
        ("DRILL_RING_RISK", "钻孔与焊环 · 破环 / 小孔或窄焊环", "P0 / P1"),
        ("EDGE_CLEARANCE", "板边退让", "P1"),
        ("POWER_TRACE_THIN", "电源线宽", "P1"),
        ("DECOUPLING_TOO_FAR", "主控去耦距离", "P1"),
        ("CRYSTAL_TOO_FAR", "晶振距离", "P1"),
    ]
    rows = [(label, "PCB_" + key, level, deep["counts"][key.lower()]) for key, label, level in rules]
    issue, = deep["issues"]
    require(issue["code"] == "PCB_CLEARANCE_RISK" and issue["severity"] == "error", "Check sample 04")
    crops = "".join(f'<figure>{svg(c["path"])}<figcaption>{escape(c["summary"])}</figcaption></figure>'
                    for c in deep["crops"])
    return f'''<article class="deep">
{title("8 项离线 PCB 深度体检", "<samp>deep_check · 样例 04</samp>")}
<div class="deep-grid"><div>
{table(["检查项", "规则", "返工级别", "检出"], rows, "deep-rules")}
<p>间距阈值为 {deep["clearance_mil"]} mil。去耦与晶振距离需要原理图信息。NPTH 包含封装及板级 layerId=12 无网络 FILL 圆孔与槽孔，只检查走线、焊盘与过孔，未覆盖铺铜轮廓及三维紧固件。检出为 0 也可能是没有适用对象。</p>
</div><div class="inset">
<span class="tag P0">P0</span><b>{escape(" · ".join(issue["targets"]))}</b>
<p>顶层异网铜间距 <strong>{issue["metric_mil"]} mil</strong>（{issue["metric_mm"]} mm），负值表示几何相交。</p>
{crops}</div></div></article>'''


def schematic_panel():
    sheet = dict(title="接口页", drawing_frames=[dict(device_name="Drawing-Symbol_A4", size="A3",
                                                       width=1675, height=865, part_bbox=[459.5, 190.5, 1160.5, 7])],
                 components=[dict(designator="R1", x=1520, y=450), dict(designator="C1", x=800, y=100)],
                 net_flag_nodes=[dict(net="RST", x=385, y=570), dict(net="KEY_UP", x=390, y=568),
                                 dict(net="OUT", x=1615, y=540)],
                 floating_net_labels=[dict(value="SDA", x=220, y=420), dict(value="SCL", x=224, y=422)])
    overlap, label_overlap, outside, in_title = check_schematic_layout({"schematics": [sheet]})
    cards = []
    for name, issue, explanation in (
        ("端口 / 器件重叠", overlap, "异网端口中心间距小于 8.5 或不同位号器件中心间距小于 5 时提醒。"),
        ("网络标签互叠 / 压器件", label_overlap, "按保守文字展开矩形（字高 < 10）检出锚点过近、横/竖排互叠（连环压字合并）及压穿器件本体；引脚外侧展开豁免。"),
        ("越出显式图框", outside, "模板名为 A4。即使属性写成 A3，仍按 A4 范围加 2 个单位的容差检查。"),
        ("侵入标题栏", in_title, "器件或端口中心落在右下角标题栏内时提醒。整页外框不作为标题栏。"),
    ):
        cards.append(f'''<div class="inset"><span class="tag P1">P1</span><b>{name}</b>
<p><samp>{escape(issue["code"])}</samp></p>{escape(issue["message"])}
<p>{explanation}</p></div>''')
    return f'''<article>{title("4 项原理图图面检查", "<small>合成图页 · 原图坐标单位</small>")}
<div class="split sch-rules">{"".join(cards)}</div>
<p>四项均为 P1，不阻断固件草稿生成。公开样例 01–06（含 03 两版）均为 0 误报。无显式图框时仅检查重叠与标签。</p></article>'''


def layout(pcb):
    sample = "04_pcb_layout_demo"
    require(len(pcb["crops"]) == 2 and not pcb["visual_review_executed"], "PCB fixture changed")
    buttons = ['<button data-view="overview" aria-pressed="true">整板</button>']
    views = [f'<div id="overview">{svg(pcb["overview_svg"])}</div>']
    for crop in pcb["crops"]:
        i = crop["index"]
        issue = pcb["issues"][i-1]
        box = crop["bbox"]
        label = {"overlap": "同面重叠", "silk": "丝印压焊盘", "silktext": "丝印文字互叠"}[crop["tag"]]
        x = (box["x1"] + box["x2"]) / 2
        y = -(box["y1"] + box["y2"]) / 2  # PCB mil coordinates to SVG
        buttons.append(f'<button data-view="crop{i}" data-x="{x}" data-y="{y}" '
                       f'aria-pressed="false">#{i} {label}</button>')
        views.append(f'''<div id="crop{i}" hidden><strong>#{i} {escape(issue["message"])}</strong>
<p>异常边界 (mil) · ({box["x1"]}, {box["y1"]}) → ({box["x2"]}, {box["y2"]})</p>
{svg(crop["path"])}</div>''')
    stats = pcb["stats"]
    return f'''<article class="switcher pcb"><div class="badge">纯手写 MIT 合成演示，禁止打样或上电</div>
<samp>{sample}</samp><h1>2D PCB 图面初筛</h1>
<p>{stats["components"]} 个器件 · {stats["pads"]} 个焊盘 · {stats["vias"]} 个过孔 · {stats["traces"]} 段走线</p>
<p class="warning">未执行 AI 实图复核。仅按坐标初筛，需原生 DRC 与人工复核。</p>
<div class="options">{"".join(buttons)}</div><div class="viewer">{"".join(views)}</div></article>
{deep_panel(pcb["deep_check"])}{schematic_panel()}'''


def ledger_panel():
    ledger = read(ROOT / "docs/open_hardware_validation.md").replace("`", "")

    def rows(header):
        lines = ledger.split(header, 1)[1].splitlines()
        for line in lines[2:]:
            if not line.startswith("|"):
                break
            yield [c.strip() for c in line.strip("|").split("|")]

    sources = {number: (name, repo, license_id)
               for number, name, _, repo, license_id, _ in rows("| 编号 | 板卡简称 |")}
    entries, seen = [], set()
    total45 = total40 = poured_faults = 0
    peak = 0
    for number, times, opens, rings, risks, note in rows("| 编号 | 耗时 4.5 / 4.0 (ms) |"):
        key = number.split()[0]
        name, repo, license_id = sources[key]
        upstream = re.match(r"\[([\w.-]+/[\w.-]+)\]\(", repo)
        require(upstream and license_id in {"MIT", "Apache-2.0", "CERN-OHL-P-2.0"}, "Check public attribution")
        seen.add(key)
        ms45, ms40 = map(float, times.split("/"))
        peak = max(peak, ms45, ms40)
        count45, count40 = map(int, risks.split("/"))
        total45 += count45
        total40 += count40
        if "铺铜全通" in note:
            poured_faults += int(opens)
        entries.append((number, name, license_id, times, opens, rings, risks, note, upstream[1]))
    require(seen == {str(i) for i in range(1, 17)} and len(entries) == 17
            and {row[0] for row in entries if row[0].startswith("10 ")} == {"10 默认", "10 切板"},
            "Check deep validation scope")
    count = len(seen)
    require(f"{count}/{count} 块（{len(entries)}/{len(entries)} 入口）全部零崩溃" in ledger
            and "NPTH 安装孔均 **0 破环误报" in ledger
            and poured_faults == 0, "Recheck validation summary")
    metrics = [
        ("零崩溃", f"{count}/{count}", f"{len(entries)} 入口"),
        ("单次最大耗时", f"{peak / 1000:.4f}s", "双档深度检查"),
        ("铺铜大板", "0", "断路误报"),
        ("槽孔 / NPTH", "0", "破环误报"),
        ("间距风险总数", f"{total45} → {total40}", "4.5 → 4.0 mil"),
    ]
    cards = "".join(f"<div><dt>{label}</dt><dd>{value}</dd><small>{detail}</small></div>"
                    for label, value, detail in metrics)
    headers = ["编号", "板卡简称", "许可证", "耗时 4.5 / 4.0 (ms)", "断路网数", "钻孔/焊环（错/警）",
               "间距风险 4.5 / 4.0 mil", "说明", "上游仓库"]
    return f'''<article id="open-hardware">
{title(f"{count} 块宽松许可开源大板实测", f'<a href="{REPO}/blob/main/docs/open_hardware_validation.md">脱敏账本 ↗</a>')}
<dl class="metrics">{cards}</dl>
<p>第 10 号分体键盘按默认板和核心板分别检查。两档间距风险按全部入口相加，阈值收窄会减少提示，制板要求仍以板厂规则为准。</p>
{table(headers, entries, "hardware")}
<p>本表只展示历史离线检查结果。无 PCB 的入口没有板图检查数据，原图未布线的网络仍会计入断路网数。</p></article>'''


def evidence(readme):
    # Historical evidence only. Never invoke a provider or publish traces.
    summary = json.loads(read(ROOT / "benchmarks/results/benchmark_summary.json"))
    require(summary["generated_at"].startswith("2026-12-25") and not summary["dry_run"],
            "Review the benchmark date before publishing")
    models = [m for m in summary["models"] if m["status"] == "evaluated"]
    a_rows = [(m["vendor"], m["platform"], m["model"], "通过" if m["pass_at_1"] else "未通过",
               m["total_tokens"], m["latency_ms"]) for m in models]
    vendors = len({m["vendor"] for m in models})
    passed = sum(m["pass_at_1"] for m in models)
    require(all(m["signal_coverage"] == 1 and m["c_syntax_ok"] and m["compiler_checked"]
                and m["compiler"] == "sdcc" for m in models), "Recheck path A evidence")
    hosts = readme.split("### 路径 B：2026-12-25", 1)[1].split("\n### ", 1)[0]
    b_rows = []
    for line in hosts.splitlines():
        if line.startswith("| `"):
            cells = [c.replace("`", "").strip() for c in line.split("|")[1:6]]
            b_rows.append(cells)
    require(len(b_rows) == 9, "Recheck archived host table")
    b_models = {row[1] for row in b_rows}
    for expected in (
        "GPT-6.3-Astra (Medium)",
        "Claude Opus 5.5 (Medium)",
        "MiniMax-M4",
        "腾讯混元 4（Tencent Hunyuan 4）",
        "Grok 4.7",
    ):
        require(expected in b_models, f"Missing expected Path B model: {expected}")
    hardware = ROOT / "docs/hardware_validation"
    proofs = []
    for board, chip, scope in [
        ("stm32f103", "STM32F103C8T6", "交叉编译与链接 · 5 条链接警告，未烧录"),
        ("ch32v203", "CH32V203C8T6", "交叉编译与链接 · 未烧录"),
        ("esp32", "ESP32-C3", "仅目标对象文件 · 未全量 ROM 链接，未烧录"),
        ("stc89c52rc", "STC89C52RC", "旧样板实板串口闭环 · 3 个按键与 I²C 探测"),
    ]:
        if board == "stm32f103":
            require(chip + " L5" in read(hardware / board / "validation.md"), "Check STM32 level")
            level = "L5"
        else:
            record = json.loads(read(hardware / board / "build_summary.json"))
            level = record["validation_level"].split("_")[0]
        proofs.append(f'<div class="inset"><small>{chip}</small><h2 class="pass">{escape(level)}</h2>{scope}</div>')
    base = summary["baseline"]["01_normal_stm32_board"]
    return f'''<article><samp>HARDWARE VALIDATION</samp><h1>跨架构实证</h1>
<div class="proofs">{"".join(proofs)}</div>
<p>各板卡独立记账，仅 STC89C52RC 有本次收录的实板串口记录。
<a href="{REPO}/tree/main/docs/hardware_validation">查阅原始记录 ↗</a></p></article>
{ledger_panel()}
<article><samp>2026-12-25 / V3</samp><h2>路径 A · 标准按量 API</h2>
<h2 class="pass">{vendors} 厂商 · {passed}/{len(models)} 首轮通过</h2>
<p>样例 01 · Pass@1，信号脚覆盖 100%，宿主 SDCC 编译通过。输入由 {base["raw_esch_chars"]:,} 字符精简至 {base["compact_prompt_chars"]:,} 字符。</p>
{table(["研发厂商","接入平台","模型","首轮","Token","耗时 ms"],a_rows,"bench")}
<p><a href="{REPO}/blob/main/benchmarks/results/benchmark_report.md">按量评测报告 ↗</a></p></article>
<article><samp>2026-12-25 / V3</samp><h2>路径 B · 编程宿主交互验证</h2>
<p>独立记账，仅列有完整留证的闭卷轮次。不并入路径 A 的厂商数、Pass@1、Token 成本或排名。</p>
{table(["宿主","模型","01 覆盖与映射","校验与自修复","02 / 门禁阻断"],b_rows,"bench")}
<p>宿主手写草稿经 SDCC 4.5.0 复核。<a href="{REPO}/blob/main/README.md">核对留证范围 ↗</a></p></article>'''


CSS = """
:root{color-scheme:dark;--bg:#080e16;--panel:#101a27;--line:#243344;--text:#edf5ff;
 --muted:#a1b3c8;--green:#63ebc2;--amber:#f7c478;--mono:Consolas,"SFMono-Regular",monospace}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif;
 overflow-wrap:anywhere}
main,footer,header>div{width:min(1192px,94%);margin:auto}
header{background:#0c1420;border-bottom:1px solid var(--line)}
header>div,.row,.title,.actions,.brand,.options,.eyebrow{display:flex;align-items:center;gap:12px}
header>div,.row,.title{justify-content:space-between}
header>div{min-height:80px}
.brand{font:bold 23px/1.3 var(--mono);letter-spacing:-1px}
.brand svg{width:42px;height:42px}
.mode,.eyebrow,.pass,a,.static,.pins td:nth-child(3),samp{color:var(--green)}
.mode{font-weight:600}
.quick{font-size:14px;border:1px solid #31594f;border-radius:7px;padding:7px 12px;white-space:nowrap}
#quickstart{scroll-margin-top:16px}
i{display:inline-block;width:8px;height:8px;border-radius:50%;background:currentColor;box-shadow:0 0 12px #63ebc277}
.mode i{margin-right:9px}
nav{display:grid;grid-template-columns:repeat(5,1fr);margin:18px 0 22px;border-bottom:1px solid var(--line)}
button,a{cursor:pointer;font:inherit;text-decoration:none}
button,.primary{display:inline-flex;align-items:center;justify-content:center;gap:9px;padding:9px 17px;
 border:1px solid #34485e;color:#d9e8f8;background:#172536;border-radius:7px;font-size:14px;font-weight:600}
nav button{font-size:16px;min-height:58px;border:0;border-bottom:2px solid transparent;border-radius:0;
 color:var(--muted);background:none}
nav svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linejoin:round;stroke-linecap:round}
nav button[aria-selected=true]{color:var(--green);background:linear-gradient(transparent,#63ebc213);border-color:currentColor}
button:hover,a:hover{color:white;background-color:#203548}
.primary,button[aria-pressed=true]{background:var(--green);border-color:var(--green);color:#09241d}
.primary:hover{color:#09241d;background:#9dffdf}
:focus-visible{outline:2px solid #72c1ff;outline-offset:3px}
article{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:24px;min-width:0}
section,.split,.proofs{display:grid;gap:18px;grid-template-columns:minmax(0,1fr)}
.split{grid-template-columns:repeat(2,minmax(0,1fr))}
.sch-rules{grid-template-columns:repeat(2,minmax(0,1fr))}
.hero{background:linear-gradient(115deg,#112334,#0d1826 56%,#101f2f);border-color:#2c4052;align-items:center;padding:28px 34px}
.eyebrow{font:600 14px var(--mono)}
.eyebrow span,small,p,.stats,.not_executed,.matrix td:last-child{color:var(--muted)}
.eyebrow span,small,samp{font:13px/1.6 var(--mono)}
h1,h2{line-height:1.35;margin:12px 0}
h1{font-size:clamp(27px,3vw,40px);letter-spacing:-1px}
h2{font-size:20px}
.title{margin-bottom:16px}
.title h2{margin:0}
.stats{display:flex;gap:clamp(18px,3vw,42px);font-size:13px;margin:20px 0}
.stats b{display:block;font:bold 30px/1.2 var(--mono);color:var(--text)}
.stats div:first-child b{color:var(--green)}
p{font-size:14px;margin:15px 0}
article>p:last-child{margin-bottom:0}
.warning,.manual_check,.caution,.badge{color:var(--amber)}
.actions,.options{flex-wrap:wrap}
.diagram{text-align:center;background:radial-gradient(#3c566a57 1px,transparent 1px) 0 0/17px 17px}
.chip{display:block;width:100%;font:600 15px var(--mono)}
.copy:before{content:"";width:10px;height:12px;border:1.5px solid;border-radius:2px;box-shadow:-3px -3px 0 -1px #172536,-3px -3px 0 0 currentColor}
.scroll,pre{min-width:0;max-width:100%;overflow:auto;scrollbar-color:#43576c #0b131e}
.pinout-stats{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}
.pinout-stats span{padding:3px 11px;border:1px solid #34485e;border-radius:20px;color:#c7d9ed;font-size:13px}
.pinout-grid{display:grid;grid-template-columns:minmax(0,1fr) 278px;gap:16px;align-items:start}
.pb-pinout-svg{display:block;width:100%;min-width:790px;height:auto}
.pb-pin-node{cursor:pointer}
.pb-pin-node:hover .pb-pin-card{fill:#213a55}
.pb-pin-node:is(.is-selected,:focus-visible) .pb-pin-card{stroke-width:2.8;fill:#243d59}
.pb-pin-node:focus,.pb-pin-node:focus-visible{outline:none}
.pb-pin-node:focus-visible .pb-pin-card{filter:drop-shadow(0 0 6px rgba(255,255,255,.35))}
.pinout-detail{display:grid;gap:12px;border:1px solid var(--line)}
.pinout-detail p{margin:0}
.pinout-detail code{font:13px/1.6 var(--mono);background:var(--panel);padding:8px;border-radius:6px}
.pinout-detail strong{font-size:17px}
@media(max-width:1180px){.pinout-grid{grid-template-columns:minmax(0,1fr)}}
table{border-collapse:collapse;width:100%;font-size:14px;text-align:left}
th,td{padding:8px;border-bottom:1px solid var(--line)}
th{color:#a5b9d0;background:#162333;font-weight:500}
.pins,.bench{white-space:nowrap;font:14px/1.45 var(--mono)}
.pins td:first-child{color:var(--muted)}
tbody tr:hover{background:#1b2a39}
.matrix td{padding:13px 6px}
.matrix td:nth-child(-n+2){white-space:nowrap}
.matrix td:last-child{font-size:13px}
.samples{font-size:14px;min-width:820px}
.samples td:nth-child(-n+4){white-space:nowrap;font:13px var(--mono)}
.samples td:nth-child(4){color:var(--green)}
.samples td:nth-child(5){min-width:150px}
.buckets{display:grid;grid-template-columns:repeat(6,1fr);gap:10px}
.buckets div{padding:12px;background:#0a141f;border-radius:9px;color:var(--muted);font-size:14px}
.buckets dd{margin:4px 0 0;font:bold 24px var(--mono);color:var(--text)}
.buckets div:first-child dd{color:#ffadb3}
.buckets div:nth-child(2) dd{color:var(--amber)}
.buckets div:last-child dd{color:var(--muted)}
pre{font:14px/1.7 var(--mono);background:#080f19;color:#cedff2;border-radius:8px;
 border:1px solid var(--line);margin:12px 0 0;padding:16px;max-height:470px;tab-size:4}
#report,#config,#response,footer pre{white-space:pre-wrap}
.options button{font-family:var(--mono)}
summary{cursor:pointer;color:var(--green);padding:14px 0 0}
.danger{background:#381b26;border-color:#8e384a;color:#ffced4}
.danger h1,.danger samp{color:#ff8a97}
li{padding:6px 0}
li p{margin:4px 0}
.inset,.caution,.badge{padding:18px;background:#0a141f;border-radius:9px}
.proofs{grid-template-columns:repeat(4,minmax(0,1fr))}
.switcher,.inset,.deep-grid>*{min-width:0}
.tag{display:inline-block;vertical-align:middle;border:1px solid;border-radius:5px;padding:2px 8px;
 font:bold 13px/1.55 var(--mono);margin-right:10px;white-space:nowrap}
.P0{background:#371c2b;border-color:#733343;color:#ffa4af}
.P1{background:#352a19;border-color:#71532a;color:var(--amber)}
.repair .split{grid-template-columns:minmax(0,5fr) minmax(0,7fr);align-items:start}
.repair h3{margin:0;font-size:16px}
.repair ul{padding:0;margin:10px 0 0;list-style:none;font-size:14px}
.repair li{border-top:1px solid var(--line);margin-top:7px;padding:10px 0 0}
.repair li samp{display:block;margin-bottom:4px;color:#97caff}
.repair .row{margin-top:18px;flex-wrap:wrap}
.repair pre{white-space:pre-wrap;max-height:17em}
.deep-grid{display:grid;grid-template-columns:minmax(0,1.85fr) minmax(0,1fr);gap:20px;align-items:start}
.deep figure{margin:0}
.deep figure svg{display:block;width:100%;max-height:340px}
.deep figcaption{text-align:center;color:var(--muted);font-size:13px;margin-top:8px}
.deep strong{color:#ffa4af}
.deep-rules{min-width:580px}
.deep-rules td{padding-block:13px}
.deep-rules td:nth-child(2),.hardware td:nth-child(2){font:13px/1.55 var(--mono);color:#b3d7ff}
.deep-rules td:nth-child(n+3){font:bold 14px var(--mono);white-space:nowrap}
.deep-rules td:last-child{text-align:center}
.deep-rules tbody tr:first-child{color:#ffa4af;background:#2a1e2c}
.metrics{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px}
.metrics div{padding:15px;background:#0a141f;border:1px solid var(--line);border-radius:10px}
.metrics dt{font-size:14px}
.metrics dd{font:bold clamp(20px,2vw,28px)/1.3 var(--mono);margin:6px 0;color:var(--green)}
.metrics div:last-child dd{color:var(--amber)}
.hardware{min-width:1120px;table-layout:fixed;font-size:13px;font-variant-numeric:tabular-nums}
.hardware th:nth-child(1){width:7%}
.hardware th:nth-child(2){width:16%}
.hardware th:nth-child(3){width:11%}
.hardware th:nth-child(4){width:12%}
.hardware th:nth-child(5){width:7%}
.hardware th:nth-child(6),.hardware th:nth-child(7){width:10%}
.hardware th:nth-child(8){width:14%}
.hardware th:nth-child(9){width:13%}
.hardware th:nth-child(1),.hardware td:nth-child(1),.hardware td:nth-child(3),.hardware td:nth-child(n+4):nth-child(-n+7){white-space:nowrap}
.hardware td:nth-child(7){color:var(--amber)}
.hardware td:last-child{color:var(--muted)}
.caution,.badge{background:#392b19;border:1px solid #765532}
.caution{margin-top:16px}
.patch{padding:12px 0;max-height:none}
.patch span{display:inline-block;padding:0 15px;min-width:100%}
.add{color:#8df3c5;background:#10342a}
.del{color:#ffadb3;background:#3b1c29}
.hunk{color:#71beff}
.badge{position:sticky;top:6px;width:fit-content;margin:0 0 14px auto;padding:9px 12px;font-weight:bold;z-index:1}
.viewer{text-align:center;margin-top:18px}
.viewer>div>svg{display:block;margin:auto;width:100%;max-height:66vh}
.marker{cursor:pointer;fill:#ffe19c;font:bold 80px var(--mono)}
.marker circle{fill:#ffc05018;stroke:#ffe19c;stroke-width:6}
.marker:hover circle{fill:#ffc05055}
footer{margin:30px auto 60px;border-top:1px solid var(--line);padding-top:24px}
footer .row{margin-top:20px}
.trio svg{display:block;width:100%;min-width:680px;max-height:390px}
#notice{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:#e8fff5;
 color:#0c2420;padding:12px 20px;border-radius:8px;z-index:2}
@media(max-width:1000px){
 .buckets{grid-template-columns:repeat(3,1fr)}
 .split,.repair .split,.deep-grid{grid-template-columns:minmax(0,1fr)}
 .metrics{grid-template-columns:repeat(3,minmax(0,1fr))}
 .hero{grid-template-columns:1.1fr 1fr;padding:20px}
 header>div{flex-wrap:wrap;padding:14px 0}
 header .credit{order:3;width:100%;color:#bfd0e3}
 nav button{font-size:14px;padding:8px}
 .proofs{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:800px){
 .hero{grid-template-columns:minmax(0,1fr)}
 .diagram{max-width:520px;margin:auto;width:100%}
 nav button{flex-direction:column;font-size:13px;gap:5px;padding:10px 0}
}
@media(max-width:600px){
 .buckets{grid-template-columns:repeat(2,1fr)}
 body{font-size:14px}
 .brand{font-size:19px;gap:7px}
 .brand svg{width:32px;height:32px}
 header>div{gap:6px}
 .mode,.credit,.eyebrow,.eyebrow span,small,samp{font-size:12px}
 .mode i{display:none}
 .eyebrow{flex-wrap:wrap;gap:6px}
 nav{margin:10px 0 14px}
 nav button{font-size:12px}
 article,.hero{padding:15px;border-radius:10px}
 .stats{justify-content:space-between;margin:12px 0}
 .stats b{font-size:24px}
 .actions,.options{gap:7px}
 button,.primary{font-size:13px;padding:9px}
 .hal .options button{padding:10px 5px;flex:1}
 .matrix td,td,th{padding:9px 4px}
 .matrix td:last-child,.matrix,.pins{font-size:12px}
 .pins{font-size:11px}
 .pins td,.pins th{padding-inline:2px}
 .inset,pre{padding:10px;font-size:12px}
 h2{font-size:17px}
 .proofs{gap:8px}
 .quick{font-size:12px;padding:4px 8px}
 header .mode{width:100%;order:2}
 .metrics{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
 .metrics div{padding:10px}
 .metrics div:last-child{grid-column:1/-1}
 .repair .options button{flex:auto}
 .repair h3{font-size:14px}
 .repair pre{max-height:22em}
 .deep-grid{gap:12px}
 .hardware td,.hardware th{padding:8px}
 .deep-rules td{padding:9px 6px}
 .row,.title{flex-wrap:wrap;gap:6px}
 section,.split{gap:12px}
}
"""


JS = """
'use strict';
const byId = id => document.getElementById(id);
const tabs = [...document.querySelectorAll('[role=tab]')];
function select(tab) {
  for (const item of tabs) {
    item.setAttribute('aria-selected', item === tab);
    item.tabIndex = item === tab ? 0 : -1;
    byId(item.getAttribute('aria-controls')).hidden = item !== tab;
  }
}
tabs.forEach((tab, i) => {
  tab.onclick = () => select(tab);
  tab.onkeydown = event => {
    const next = {ArrowRight:i+1, ArrowLeft:i-1, Home:0, End:tabs.length-1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const target = tabs[(next+tabs.length)%tabs.length];
    select(target);
    target.focus();
  };
});
for (const group of document.querySelectorAll('.switcher')) {
  const buttons = group.querySelectorAll('[data-view]');
  for (const button of buttons) {
    button.onclick = () => {
      for (const item of buttons) {
        item.setAttribute('aria-pressed', item === button);
        byId(item.dataset.view).hidden = item !== button;
      }
    };
  }
}
for (const view of document.querySelectorAll('.pinout-view')) {
  const pins = [...view.querySelectorAll('[data-pin-num]')];
  const rows = new Map([...view.querySelectorAll('[data-pin]')].map(row => [row.dataset.pin, row.dataset]));
  function showPin(pin) {
    const info = rows.get(pin.dataset.pinNum);
    for (const node of pins) {
      node.classList.toggle('is-selected', node === pin);
      node.setAttribute('aria-pressed', node === pin);
    }
    for (const field of view.querySelectorAll('[data-field]')) {
      field.textContent = info[field.dataset.field];
    }
  }
  for (const pin of pins) {
    pin.onclick = () => showPin(pin);
    pin.onkeydown = event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        showPin(pin);
      }
    };
  }
  showPin(pins.find(pin => ['forbidden', 'warning'].includes(pin.dataset.category)) || pins[0]);
}
// Also let visitors tap either finding directly in the board drawing.
const board = document.querySelector('#overview svg svg');
for (const button of document.querySelectorAll('#pcb .pcb button[data-x]')) {
  const marker = document.createElementNS(board.namespaceURI, 'g');
  marker.setAttribute('transform', 'translate('+button.dataset.x+' '+button.dataset.y+')');
  marker.setAttribute('class', 'marker');
  const label = document.createElementNS(board.namespaceURI, 'text');
  label.textContent = button.textContent.split(' ')[0];
  label.setAttribute('x', 85);
  label.setAttribute('y', 26);
  const hit = document.createElementNS(board.namespaceURI, 'circle');
  hit.setAttribute('r', 76);
  marker.append(hit, label);
  marker.onclick = () => {
    button.click();
    button.focus({preventScroll:true});
    button.scrollIntoView({block:'center'});
  };
  board.append(marker);
}
let timer;
async function copy(target) {
  const text = target.textContent;
  let copied = false;
  try {
    await navigator.clipboard.writeText(text);
    copied = true;
  } catch {
    target.scrollIntoView({block:'center'});
    const selection = window.getSelection();
    selection.selectAllChildren(target);
    try { copied = document.execCommand('copy'); } catch {}
    if (copied) selection.removeAllRanges();
  }
  const notice = byId('notice');
  notice.textContent = copied ? '已复制到剪贴板' : '已选中内容，请手动复制';
  notice.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => notice.hidden = true, 2600);
}
for (const button of document.querySelectorAll('[data-copy]')) {
  button.onclick = () => copy(byId(button.dataset.copy));
}
"""


def page(tmp):
    readme = read(ROOT / "README.md")
    snapshot = re.search(r"(\d+) 个模块、(\d+) 项单测", readme)
    require(snapshot, "Check README test snapshot")
    project = EXAMPLES / "04_pcb_layout_demo"
    analysis = analyze_project(project)
    pcb = inspect_and_render_pcb_layout(project, tmp / "pcb", analysis=analysis)
    pcb_brief = build_repair_brief(analysis, layout_check=pcb)
    tabs = [
        ("normal", "正常板体检", "M5 5h14v14H5z M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3M9 9h6v6H9z",
         normal_board(tmp)),
        ("fault", "故障阻断", "M12 2l9 4v6q-1 7-9 10Q4 19 3 12V6z M12 8v5m0 3v.5", faulty_board(tmp, pcb_brief)),
        ("revision", "改版 Diff", "M6 4v16m0-8q12 1 12-6M3 6l3-3 3 3M15 8l3-3 3 3", revision()),
        ("pcb", "PCB 定位", "M3 3h18v18H3zM3 9h6v6h6v6M15 3v6h6M8 8h2v2H8z", layout(pcb)),
        ("evidence", "实证评测", "M3 3v18h18M8 16v-5m5 5V5m5 11V8", evidence(readme)),
    ]
    buttons, panels = [], []
    for index, (name, label, icon, content) in enumerate(tabs):
        buttons.append(f'''<button id="tab-{name}" role="tab" aria-controls="{name}"
aria-selected="{str(index == 0).lower()}" tabindex="{-1 if index else 0}">
<svg aria-hidden="true" viewBox="0 0 24 24"><path d="{icon}"/></svg>{label}</button>''')
        panels.append(f'''<section role="tabpanel" id="{name}" aria-labelledby="tab-{name}"
{ "hidden" if index else "" }>{content}</section>''')
    commands = ("pip install pinbridge-eda\n"
                f"git clone {REPO}.git\n"
                "Set-Location pinbridge-eda\n"
                "python scripts/build_pages_demo.py && Start-Process site/index.html")
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>PinBridge-EDA · 引脚体检与硬件改版交互展台</title>
<style>{CSS}</style></head>
<body>
<header><div><div class="brand">
<svg viewBox="0 0 44 44" aria-hidden="true"><rect x="1" y="1" width="42" height="42" rx="10" fill="#63ebc2"/>
<g stroke="#0a2731" stroke-width="3" fill="none"><path d="M10 31V13h17a7 7 0 0 1 0 14H17V20h8"/>
<circle cx="10" cy="32" r="2"/><circle cx="26" cy="20" r="2"/></g></svg>PinBridge-EDA</div>
<div class="credit">个人独立开源参赛作品（MIT）· 非嘉立创/EasyEDA 官方出品</div>
<div class="mode"><i></i>在线只读交互展台 · 零安装体验</div>
<a class="quick" href="#quickstart">快速上手 ↓</a></div></header>
<main><nav role="tablist" aria-label="交互样例">{"".join(buttons)}</nav>
{"".join(panels)}</main>
<footer><div class="actions"><a class="primary" href="{REPO}/releases/latest">Windows 免装便携包 · 11.3 MB ↗</a>
<a href="{REPO}/blob/main/docs/KNOWN_LIMITATIONS.md">已知限制 ↗</a>
<a href="https://jlc-ext.com/item/eda_wlpvltbk/pinbridge-eda-bridge">嘉立创扩展广场 ↗</a>
<a href="https://www.bilibili.com/video/BV1Cu2KzWENK/">v0.3.0 实机演示 ↗</a>
<a href="{REPO}">GitHub 仓库 ↗</a></div>
<div class="row" id="quickstart"><h2>快速上手</h2>{copy_button("commands","复制命令")}</div>
<p>第一行安装命令行工具。其余三行从源码重建展台，需要 PowerShell 7、Python 3.10+ 和 Git。</p>
{code(commands,"commands")}
<div class="row"><h2>pinbridge doctor · 零弹窗离线诊断</h2>{copy_button("doctor-cmd","复制命令")}</div>
<p>在仓库根目录设置 PYTHONPATH=src 后运行。零第三方依赖，仅静态检查可选工具链与 MCP stdio 能力，不拉起 lceda-pro 客户端。</p>
{code("python -m pinbridge_eda doctor --json","doctor-cmd")}
<p>v0.3.2 开发快照 · 接口审计、收敛追踪、证据绑定与离线 HTML 签核报告 · topology/、web/services/、firmware/、web/static/app*.js（9 模块）</p>
<p>6 套公开样例 · {snapshot[1]} 个模块 · {snapshot[2]} 项单测 · 离线原理图 SVG 渲染 · pinbridge doctor · Diff 6 桶统计 · L4 规则库覆盖 {len(list_supported_l4_profiles())} 个 MCU 家族/子系</p>
<p>运行 <code>analyze --compact --json</code> 可查看与 MCP 一致的 <code>l4_summary</code>。引脚复用与耐压请按具体料号复核。</p>
<p>本页展示公开样例的构建快照，交互全部在浏览器内完成。外部链接需联网。</p></footer>
<div id="notice" role="status" hidden></div>
<script>{JS}</script></body></html>
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", "--output", type=Path, default=ROOT / "site")
    args = parser.parse_args()
    start = time.perf_counter()
    with _workspace() as tmp:
        html = page(Path(tmp))
    require(not re.search(r"(?i)\b[a-z]:[\\/]|appdata|pinbridge_archive|/(?:home|users|tmp)/|"
                          r"sk-[\w-]{16,}|(?:api[_-]?key|authorization)\W+[\w-]{12,}", html),
            "Unexpected private data in public output")
    output = args.output_dir / "index.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(html.encode("utf-8"))
    print(f"index.html: {output.stat().st_size} bytes in {time.perf_counter()-start:.3f}s")


if __name__ == "__main__":
    main()
