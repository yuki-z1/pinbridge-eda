"""Static choice cards and build-time S2 comparisons for the Pages showcase."""
from copy import deepcopy
from html import escape
import json

from pinbridge_eda.agent_workflow import run_agent_gate
from pinbridge_eda.evidence import compute_project_fingerprint
from pinbridge_eda.requirements import extract_requirements_draft, record_approved_requirement_change


def _stale_report(tmp, examples):
    # Evidence binding needs a project, not an analysis JSON. Keep both switches
    # in example 06 and change only the labels on a temporary copy.
    relative = "sch/MainSch/P1.esch2"
    project = tmp / "design-project"
    sheet = project / relative
    sheet.parent.mkdir(parents=True)
    source = (examples / "06_esp32_strapping_demo" / relative).read_text(encoding="utf-8")
    sheet.write_bytes(source.encode())
    index = project / "keys.eprj3"
    index.write_bytes(b"{}")
    old = compute_project_fingerprint(index)
    for before, after in (("SW1", "K1"), ("SW_BOOT", "K3"), ("KEY_USER", "KEY1"), ("KEY_DOWNLOAD", "KEY3")):
        source = source.replace(f'"{before}"', f'"{after}"')
    sheet.write_bytes(source.encode())
    req = extract_requirements_draft(project)
    return run_agent_gate(project, tmp / "design-stale", "S2_SCH", requirements=req,
                          evidence_report={"evidence_fingerprint": old})


def acceptance_cases(tmp, examples, table):
    pins = [dict(pin_num=str(i), net=f"KEY{i}", role="GPIO", peers=[dict(designator=f"K{i}")])
            for i in (1, 3)]
    board = dict(project_name="双独立按键", mcu=dict(designator="U1", name="Controller", pins=pins),
                 components=[dict(designator=k, name="Switch") for k in ("K1", "K3")],
                 power_summary=dict(power_rails=["VCC", "GND"]), diagnostics=dict(issues=[]))
    req = extract_requirements_draft(board)
    req["manual_verify_items"] = [
        dict(id="trial", description="按键防误触发", stage="hardware_bench", status="verified",
             blocks_gate=True, required_evidence="按键实测记录", evidence_ref="示例记录第 3 页")]
    req["user_decisions"] = [
        dict(id="keys", confirmed_requirement="K1 和 K3 独立触发", user_quote="两个按键都要保留",
             linked_manual_ids=["trial"], linked_component_ids=["component-K1", "component-K3"],
             linked_interface_ids=["interface-1", "interface-3"])]

    def gate(folder, snapshot, baseline):
        path = tmp / "design-keys.json"
        path.write_bytes(json.dumps(snapshot, sort_keys=True).encode())
        return run_agent_gate(path, tmp / ("design-" + folder), "S2_SCH", requirements=baseline)

    ready = gate("delete", board, req)
    deleted = deepcopy(board)
    deleted["components"].pop()
    deleted["mcu"]["pins"].pop()
    lost = gate("delete", deleted, extract_requirements_draft(deleted))

    swapped = deepcopy(board)
    a, b = swapped["mcu"]["pins"]
    for field in ("net", "peers"):
        a[field], b[field] = b[field], a[field]
    gate("swap", board, req)
    swap = gate("swap", swapped, req)
    missing_req = deepcopy(req)
    missing_req["manual_verify_items"][0].pop("evidence_ref")
    missing = gate("missing", board, missing_req)
    stale = _stale_report(tmp, examples)

    approved = record_approved_requirement_change(
        req, "K1/KEY1 在左，K3/KEY3 在右", "面板转向", "同意对调 KEY1 和 KEY3，保留两路独立按键",
        target_id="keys", affected_ids=["interface-1", "interface-3"],
        updater=lambda r: r.update(required_interfaces=extract_requirements_draft(swapped)["required_interfaces"]))
    updated = gate("swap", swapped, approved)
    change = updated["baseline_approved_changes"][0]
    changes = sorted({(item["source_check"], item["code"]) for item in swap["functional_changes"]})
    errors = sorted({item["code"] for item in lost["requirements_check"]["regressed"]})

    def evidence(row):
        return "requirements_evidence=" + row["check_statuses"]["requirements_evidence"]

    rows = [
        ("1 · 保留两键", ready, "evidence_ref=" + req["manual_verify_items"][0]["evidence_ref"]
         + " · " + evidence(ready), "已提供必需引用，进入下一阶段"),
        ("2 · 删除 K3，未经审批换基线", lost, " · ".join(errors), "按原基线复核，恢复必留按键"),
        ("3 · KEY1↔KEY3 对调", swap, f'p0={swap["p0_count"]}, p1={swap["p1_count"]} · '
         + " · ".join(f"{source} / {code}" for source, code in changes), "静态问题清零仍需复核映射"),
        ("4a · 缺少必需网表外证据", missing, evidence(missing), "补齐按键实测记录的引用"),
        ("4b · 换用过期回包", stale, stale["evidence_binding"]["status"], "对当前工程重新取证"),
        ("5 · 获批后重验", updated, updated["requirements_baseline_status"] + " · " + evidence(updated),
         f'原决定：{change["previous_decision"]}。改动原因：{change["reason"]}。'
         f'新确认记录：{change["new_confirmation"]}。其余要求继续有效。'),
    ]
    expected = ("READY_FOR_NEXT_STAGE", "FUNCTIONAL_REGRESSION_HOLD", "FUNCTIONAL_REGRESSION_HOLD",
                "BLOCKED_INCOMPLETE", "MUST_FIX_P0", "READY_FOR_NEXT_STAGE")
    for (label, row, _, _), decision in zip(rows, expected):
        if row["decision"] != decision:
            raise ValueError(f'{label} · 需复核案例说明与实际门禁决策 {row["decision"]}')
    skipped = sorted({key for _, row, _, _ in rows for key, state in row["check_statuses"].items()
                      if state == "SKIPPED"})
    results = table(["双键案例", "检查结果与来源", "S2 门禁决策", "如何处理"],
                    [(label, result, row["decision"], note) for label, row, result, note in rows],
                    "design-cases")
    return results + f'<p>SKIPPED · 本组未执行项包括 {escape("、".join(skipped))}。不等于整板签核。</p>'


STEPS = ("选方向", "选功能", "选实现方案", "看确认摘要", "查看对应验收案例")

# Each option supplies its heading and the three comparisons shown on the card.
DIRECTIONS = (
    ("quiz", "双人抢答器", "先按者亮灯，演示胜负直观", "要处理同时按下与抖动", "想体验完整 5 步"),
    ("temp", "温度报警器", "温度越界即告警", "要校准阈值与回差", "有传感器和参考温度计 · 概览"),
    ("game", "节奏记忆游戏", "跟着灯光复现节奏", "要调节拍和容错窗口", "能留时间试玩 · 概览"),
)
DEADLINES = (
    ("short", "只剩三天", "聚焦能演示的核心", "外购和返工时间紧", "已有可用器材"),
    ("long", "两周以上", "可分轮验证", "需安排采购和联调", "有时间试做与复盘"),
)
HARDWARE = (
    ("board", "已有 51 开发板（含板载显示/按键/蜂鸣器）", "少接线", "受板载复用限制", "能拿到板卡原理图"),
    ("pcb", "从零自画独立 PCB", "布局可自定", "增加制板与焊接周期", "需要自制板且有返工余量"),
)
FEATURES = (
    ("beep", "蜂鸣提示", "观众能听到结果", "需核对驱动和定时资源", "现场允许发声"),
    ("foul", "提前按键犯规判罚", "明确抢跑责任", "需处理开赛瞬间的按键", "赛制约定了犯规规则"),
    ("timer", "抢答倒计时显示", "剩余时间直观", "增加刷新与计时联调", "显示可读且时间充足"),
)
DISPLAYS = (
    ("digit", "复用 51 板载数码管", "可显示编号与秒数", "要安排扫描刷新", "板载资源可用"),
    ("led", "改用现成 LED 指示灯", "便于直接看胜负", "难以显示准确秒数", "只需区分两位选手"),
    ("screen", "外接独立 OLED/LCD 屏幕", "能显示文字和倒计时", "需接线和适配驱动", "接口、电平和工期允许"),
)
KEYS = (
    ("direct", "保留两路独立 IO 按键", "便于区分触发先后", "占用独立输入", "按原基线验收"),
    ("matrix", "改用矩阵/复用按键（需重审抢跑判定与基线）", "可复用布线", "扫描会影响时间判定", "已获批变更后再实施"),
)


def choices(group, legend, options):
    cards = []
    multi = group == "feature"
    for index, (key, name, benefit, cost, when) in enumerate(options):
        checked = " checked" if not multi and not index else ""
        cards.append(f'''<label class="design-card">
<input type="{"checkbox" if multi else "radio"}" name="design-{group}" value="{key}"
 id="design-{key}" data-label="{escape(name)}"{checked}>
<span><strong>{escape(name)}</strong><span>好处 · {escape(benefit)}</span>
<span>代价 · {escape(cost)}</span><span>适用条件 · {escape(when)}</span></span></label>''')
    return f'''<fieldset><legend>{legend}</legend><div class="design-grid">{"".join(cards)}</div></fieldset>'''


def custom(key, label):
    return f'''<label class="design-custom">自定义{label}（选填，待验证）
<input id="design-custom-{key}" type="text" maxlength="160" placeholder="写下其他{label}，带回原宿主核实"></label>'''


def panel(tmp, examples, table):
    buttons = "".join(
        f'<button data-design-step="{i}" aria-controls="design-step-{i}" '
        f'aria-current="{"step" if i == 1 else "false"}">{i} {step}</button>'
        for i, step in enumerate(STEPS, 1))
    return f'''<article id="design-wizard">
<div class="eyebrow">方案设计 · 静态展台样例</div>
<h2>双人抢答器 · 从选题到验收</h2>
<p>步骤 1–4 为纯前端教学交互示例，不联网、不调用大模型。步骤 5 为构建期真实运行 PinBridge Core / T2 <code>agent-gate</code> 的离线验收对照。浏览器中的选择不会运行门禁。</p>
<div class="design-steps" role="group" aria-label="方案设计步骤，可任意跳转">{buttons}</div>
<div class="design-state" role="status"><strong id="design-status">未确认</strong>
<span id="design-context"></span></div>
<div id="design-overview" hidden><p id="design-overview-note"></p>
<button id="design-return">切回双人抢答器完整示例</button></div>
<div id="design-step-1">
{choices("direction", "选一个演示方向", DIRECTIONS)}
<div class="design-pair">{choices("deadline", "工期", DEADLINES)}{choices("hardware", "硬件起点", HARDWARE)}</div>
{custom("direction", "方向/约束")}
</div>
<div id="design-step-2" hidden>
<div class="quiz-only"><h3>必选核心 · 两个独立按键 KEY1 / KEY3、先后锁存、主持人复位</h3>
<p>独立触发便于判定先后，需要处理消抖和同时按下。双人赛制下不可悄悄删掉必留项，如需变更须走步骤 5 的获批变更流程。</p>
{choices("feature", "可选功能 · 可多选", FEATURES)}
<p class="warning" id="design-risk" role="alert" hidden>只剩三天，抢答倒计时显示可能造成定时器与显示刷新冲突，调试风险高。先验证锁存和复位。</p></div>
{custom("feature", "功能")}
</div>
<div id="design-step-3" hidden>
<div class="quiz-only">
<p id="design-recommend" class="warning"></p>
{choices("display", "显示方案", DISPLAYS)}
{choices("keys", "按键方案", KEYS)}
<h3>方案影响</h3>
<div class="three design-impact" aria-live="polite">
<div><b>新增器件变化</b><span id="design-parts"></span></div>
<div><b>待核项变化</b><span id="design-checks"></span></div>
<div><b>调试工作变化</b><span id="design-debug"></span></div></div></div>
{custom("impl", "实现方案")}
<p>费用、引脚余量与功耗仅作定性判断，待按具体开发板型号、原厂数据手册、实时供应渠道（渠道/数量口径/日期）与实板核实。</p>
</div>
<div id="design-step-4" hidden>
<h3>选择摘要 · 复制回原宿主继续核实</h3>
<p class="warning" id="design-conflicts" role="alert" hidden></p>
<pre id="design-summary-text" tabindex="0"></pre>
<p class="warning">用户已确认选择 ≠ 工程已核实符合；若含自定义项仍为待验证。静态展台无匹配离线证据，需回原宿主核实手册与实测。</p>
<div class="actions"><button id="design-confirm-btn" class="primary">确认当前选择</button>
<button class="copy" data-copy="design-summary-text">复制 4 行选择摘要</button></div>
</div>
<div id="design-step-5" hidden>
<p class="warning" id="design-link" role="status"></p>
<strong class="warning">用户确认了选择 ≠ 工程已核实符合；工具通过不授予通电许可。</strong>
<h3>双独立按键 · 5 组验收对照</h3>
<p>基线保留 K1/KEY1、K3/KEY3。以下用合成分析快照和示例证据引用演示需求核对，未实测锁存、复位或可选功能。
第 4 组对比缺证与过期，过期回包来自公开样例 06 的双键工程副本改名之前。结果固定，不代表当前方案已通过。</p>
{acceptance_cases(tmp, examples, table)}
</div>
<div class="actions design-move"><button id="design-back" hidden>上一步</button>
<button class="primary" id="design-next">下一步</button></div>
</article>'''


CSS = """
.design-entries button{display:grid;gap:2px;padding:12px;min-width:0;font-size:16px}
.design-entries small{font:400 13px/1.5 system-ui;color:inherit}
.design-steps,.design-grid,.design-pair{display:grid;gap:10px;grid-template-columns:repeat(5,minmax(0,1fr))}
.design-steps{scroll-margin-top:12px}
.design-steps button{padding:10px 5px;min-width:0}
.design-steps [aria-current=step]{color:var(--green);border-color:currentColor;background:#11332f}
.design-state,.design-move{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin-top:18px}
.design-state{color:var(--muted);font-size:14px}
#design-status{padding:5px 10px;border-radius:6px;background:#172536;color:var(--text)}
#design-status[data-tone=warn]{background:#412d1a;color:var(--amber)}
#design-status[data-tone=confirmed]{background:#183731;color:var(--green)}
#design-confirm-btn.is-blocked{background:#303843;color:#b1bbc7;border-color:#505965;cursor:not-allowed;box-shadow:none}
#design fieldset{border:none;margin:18px 0 0;padding:0;min-width:0}
#design legend,.design-custom{font-weight:600;padding:0 0 8px}
.design-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr))}
.design-pair{grid-template-columns:repeat(2,minmax(0,1fr))}
.design-card,.design-impact>div{background:#0c1420;border:1px solid #34485e;border-radius:9px;padding:14px}
.design-card{display:flex;align-items:start;gap:9px;cursor:pointer}
.design-card input{margin:4px 0 0;width:17px;height:17px;flex-shrink:0;accent-color:var(--green)}
.design-card span span,.design-impact span{display:block;color:var(--muted);font-size:14px;margin-top:4px}
.design-card:has(:checked){border-color:var(--green);background:#11292c}
.design-card:hover,.design-card:focus-within{border-color:#72c1ff}
.design-card.recommended strong:after{content:"推荐";display:inline-block;color:var(--green);font-size:13px;
 background:#19413a;border-radius:4px;margin-left:6px;padding:0 6px}
.design-custom{display:block;margin-top:18px}
.design-custom input{display:block;width:100%;margin-top:6px;background:var(--bg);color:inherit;font:400 16px/1.5 system-ui;
 border:1px solid #34485e;border-radius:7px;padding:9px 12px}
#design-summary-text{white-space:pre-wrap;overflow-wrap:anywhere}
.design-cases{min-width:780px;table-layout:fixed}
.design-cases th:first-child{width:17%}
.design-cases th:nth-child(2){width:32%}
.design-cases td{vertical-align:top;padding:12px 8px}
.design-cases td:nth-child(3){color:var(--amber);font:14px/1.6 var(--mono)}
.design-move{justify-content:space-between}
#design-next{margin-left:auto}
@media(max-width:800px){
 .design-steps{grid-template-columns:repeat(3,minmax(0,1fr))}
 .design-pair{grid-template-columns:minmax(0,1fr)}
}
@media(max-width:600px){
 .design-entries,.design-steps{gap:6px}
 .design-entries button{padding:7px;font-size:15px}
 .design-steps{grid-template-columns:repeat(2,minmax(0,1fr))}
 .design-steps button:last-child{grid-column:1/-1}
}
"""


JS = r"""
const enterDesign = (() => {
  const root = byId('design-wizard');
  const steps = [...root.querySelectorAll('[data-design-step]')];
  const inputs = [...root.querySelectorAll('input')];
  const selected = name => inputs.filter(i => i.name === 'design-' + name && i.checked);
  const label = input => input.dataset.label;
  const put = (id, text) => { byId('design-' + id).textContent = text; };
  let step = 1;
  let state = 'pending';

  function impact(board, display, matrix, features) {
    const parts = [board ? '先复用板载资源' : '需备主控、供电及按键'];
    const checks = [board ? '板卡原理图与复用关系' : '封装、接口与供应链'];
    const debug = ['消抖、先后锁存与主持人复位'];
    function add(part, check, work) {
      parts.push(part);
      checks.push(check);
      debug.push(work);
    }
    if (display === 'digit') {
      add(board ? '已有数码管' : '独立 PCB 需另配数码管与驱动', '位选、段选及驱动能力', '扫描刷新');
    } else if (display === 'led') {
      add(board ? '确认现有 LED 可复用' : 'LED 与限流器件', '指示灯极性与限流', '校对亮灯与选手映射');
    } else {
      add('外接屏幕及连接件，增加采购费用', '总线、电平与供电余量', '屏幕初始化与刷新');
    }
    if (matrix) {
      add('可能需隔离器件', '与独立按键基线冲突，须获批变更', '重审扫描延迟、同时按下与抢跑判定');
    } else {
      add('两路独立按键', '独立 IO 余量与上拉', '分别触发两键');
    }
    for (const feature of features) {
      if (feature.value === 'beep') add(board ? '复用蜂鸣器' : '蜂鸣器与驱动', '功耗和定时资源', '提示音时序');
      if (feature.value === 'foul') add('判罚逻辑无需额外器件', '抢跑时间窗口', '开赛前后边界测试');
      if (feature.value === 'timer') add(display === 'led' ? '显示秒数需另配显示器' : '共用显示资源',
        display === 'led' ? 'LED 无法直接显示秒数，需改选' : '计时与刷新冲突', '校验倒计时精度');
    }
    put('parts', parts.join('、'));
    put('checks', checks.join('、'));
    put('debug', debug.join('、'));
    return checks.join('、');
  }

  function render(requestConfirm = false) {
    const [direction] = selected('direction');
    const [deadline] = selected('deadline');
    const [hardware] = selected('hardware');
    const [display] = selected('display');
    const [keys] = selected('keys');
    const quiz = direction.value === 'quiz';
    const short = deadline.value === 'short';
    const board = hardware.value === 'board';
    const matrix = keys.value === 'matrix';
    const features = quiz ? selected('feature') : [];
    const hasTimer = features.some(i => i.value === 'timer');
    const conflicts = [];
    const displayConflict = (display.value === 'led' && hasTimer) || (!board && display.value === 'digit');
    if (quiz && displayConflict) {
      conflicts.push(display.value === 'led'
        ? '显示冲突：改用现成 LED 指示灯无法直接显示倒计时秒数（需改选数码管/屏幕或取消倒计时）'
        : '硬件冲突：独立 PCB 无法直接复用 51 板载数码管（需重选显示方案或改为已有 51 开发板）');
    }
    if (quiz && matrix) conflicts.push('按键基线冲突：改用矩阵/复用按键与已锁定的两路独立按键（KEY1/KEY3）冲突，且尚未获批更新基线');
    const blocked = conflicts.length > 0;
    const confirmButton = byId('design-confirm-btn');
    confirmButton.classList.toggle('is-blocked', blocked);
    confirmButton.setAttribute('aria-disabled', String(blocked));
    confirmButton.textContent = blocked ? '存在冲突，暂不可确认' : '确认当前选择';
    const warning = '存在待解决冲突，当前仅可导出未确认草案，请先解决冲突后再确认';
    if (blocked && state === 'confirmed') state = 'invalid';
    if (requestConfirm && !blocked) state = 'confirmed';
    byId('design-conflicts').hidden = !blocked;
    put('conflicts', blocked ? (requestConfirm ? '确认已拦截。' : '') + warning + '。' + conflicts.join('；') : '');
    const custom = ['direction','feature','impl'].map((key, i) => {
      const value = byId('design-custom-' + key).value.trim().replace(/[\r\n\u2028\u2029]+/g, ' ');
      return value && ['方向/约束','功能','实现'][i] + '：' + value;
    }).filter(Boolean);
    const extra = custom.length ? ' · 自定义待验证 · ' + custom.join('、') : '';
    const base = [direction, deadline, hardware].map(label).join(' · ');
    const core = '两路独立按键 KEY1 / KEY3、先后锁存、主持人复位';
    const wanted = quiz ? [core, ...features.map(label)].join('、') : '概览，功能待细化';
    const impl = quiz ? [!displayConflict && label(display), !matrix && label(keys)].filter(Boolean).join('、') : '实现待选';
    const overview = direction.value === 'temp' ? '先确定报警阈值，再核对传感器量程与校准方法。'
      : '先选灯光序列长度，再试听节拍并确定判分容差。';
    byId('design-overview').hidden = quiz;
    put('overview-note', '概览分支 · ' + overview + '可补充自定义项，完整 5 步以双人抢答器为例。');
    for (const node of root.querySelectorAll('.quiz-only')) node.hidden = !quiz;
    put('context', base + (step >= 3 ? ' · ' + wanted : '') + (step >= 4 && impl ? ' · ' + impl : '') + extra);
    byId('design-risk').hidden = !(short && hasTimer);
    const recommend = quiz && short && board;
    for (const key of ['digit', 'led']) {
      byId('design-' + key).closest('label').classList.toggle('recommended', recommend && !(key === 'led' && hasTimer));
    }
    put('recommend', !board ? '独立 PCB 请补充核对封装、接口与供应链，板载方案需重新选料。'
      : recommend ? '推荐复用板载资源，跳过外购等待与接线排错。需要显示秒数时优先数码管。'
      : '先核对现有板卡的显示接口与定时资源，再决定是否外接屏幕。');
    const checks = quiz ? impact(board, display.value, matrix, features) : overview;
    const pending = blocked ? ['【待解决冲突】' + conflicts.join('；'), '待核项：' + checks] : [checks];
    if (custom.length) pending.push('自定义项待验证' + (blocked ? '：' + custom.join('、') : ''));
    const confirmed = state === 'confirmed';
    const invalid = state === 'invalid';
    let status = confirmed ? '用户已确认选择' : '未确认';
    if (invalid) status = '选项已变化，之前的确认已失效，请重新确认并复核受影响的下游项';
    if (blocked) status = warning + (invalid ? '（之前的确认已失效）' : '');
    byId('design-status').dataset.tone = blocked || invalid || custom.length ? 'warn' : confirmed ? 'confirmed' : 'pending';
    put('status', status + (custom.length ? ' · 待验证' : ''));
    const prefix = blocked ? '（含待解决冲突，仅导出草案）' : confirmed ? '' : '（未确认草案）';
    put('summary-text', [
      '已确认要求：' + prefix + [base, wanted, impl].filter(Boolean).join(' · ') + (blocked ? '' : extra),
      '仍待决定项：' + pending.join('；'),
      '允许替代的范围：' + (quiz ? '显示方案可在满足所选功能并复核后调整，独立按键变更须先获批并更新基线。'
        : '待原宿主确认，暂不授权替换。'),
      '如何验证：回原宿主核对手册、接口与供应，' + (quiz
        ? '用 agent-gate 核对基线，实板验证' + byId('design-debug').textContent + '。' : overview)
    ].join('\n'));
    const link = [];
    if (blocked) link.push('存在未解决冲突，无法直接对照独立按键基线确认通过。');
    if (invalid) link.push('选择已变动，需重新确认后再对照基线验收');
    else if (!blocked) link.push(status + '，请对照示例复核。');
    if (custom.length) link.push('当前含自定义项，下方仅覆盖双独立按键示例验收，自定义项状态：待验证');
    if (!quiz || matrix) link.push('当前方向或按键方案与示例基线不同，需单独验收。');
    put('link', link.join(' · '));
  }

  function changed() {
    if (state === 'confirmed') state = 'invalid';
    render();
  }
  function go(number) {
    step = number;
    for (const button of steps) {
      const active = Number(button.dataset.designStep) === number;
      button.setAttribute('aria-current', active ? 'step' : 'false');
      byId(button.getAttribute('aria-controls')).hidden = !active;
    }
    byId('design-back').hidden = number === 1;
    byId('design-next').hidden = number === steps.length;
    render();
    steps[number - 1].focus({preventScroll:true});
    steps[0].parentElement.scrollIntoView({block:'start'});
  }
  for (const input of inputs) input.addEventListener(input.type === 'text' ? 'input' : 'change', changed);
  for (const button of steps) button.addEventListener('click', () => go(Number(button.dataset.designStep)));
  byId('design-back').addEventListener('click', () => go(step - 1));
  byId('design-next').addEventListener('click', () => go(step + 1));
  byId('design-confirm-btn').addEventListener('click', () => render(true));
  function preset(keys) {
    for (const key of keys) {
      const input = byId('design-' + key);
      if (!input.checked) {
        input.checked = true;
        changed();
      }
    }
  }
  byId('design-return').addEventListener('click', () => {
    preset(['quiz']);
    go(1);
  });
  render();
  return entry => {
    if (entry === 'constrained') preset(['quiz','short','board']);
    go(entry === 'constrained' ? 2 : 1);
  };
})();
"""
