(function (PB) {
  "use strict";
  var $ = PB.$, esc = PB.esc, S = PB.S, Api = PB.Api;
  var DEFAULT_VB = PB.DEFAULT_VB, LAYOUT_CACHE = PB.LAYOUT_CACHE;

  /* =========================================================
   * 6. 页面渲染：1. 电路体检
   * ========================================================= */
  function pcbMismatchNotice(card, pcb) {
    if (card.code !== "PCB_NET_MISMATCH" || !pcb) return "";
    var total = pcb.mismatches_total ?? pcb.mismatch_count;
    var shown = pcb.mismatches_shown ?? (Array.isArray(pcb.mismatches) ? pcb.mismatches.length : null);
    if (total == null || shown == null || !(pcb.mismatches_truncated ?? (total > shown))) return "";
    var text = [card.title, card.why, card.fix, card.meta].join(" ");
    if (text.includes("截断") && text.includes(String(total)) && text.includes(String(shown))) return "";
    return "<p>" + esc("共 " + total + " 处引脚网络差异，当前展示前 " + shown + " 处（已截断）") + "</p>";
  }

  function l4Badge(gen) {
    var l4 = gen && (gen.l4_constraints ||
      (gen.verification_breakdown && gen.verification_breakdown.hardware_constraints));
    if (!l4 || (!l4.status && !l4.profile_id && !l4.profile_label_zh && !l4.errors && !l4.warnings)) return "";
    var errors = (l4.errors || []).length;
    var warnings = (l4.warnings || []).length;
    var tone = errors || l4.status === "fail" ? " bad" :
      warnings || l4.status === "manual_check" ? " warn" : l4.status === "pass" ? " ok" : "";
    var profile = l4.profile_id || l4.profile_label_zh || "硬件约束";
    var detail = [l4.profile_label_zh, l4.summary_zh || l4.display].filter(Boolean).join(" · ");
    return '<span class="chip' + tone + '" data-role="hero-l4-badge" title="' + esc(detail || profile) + '">' +
      "L4 " + esc(profile) + " · 冲突 " + errors + " · 提醒 " + warnings + "</span>";
  }

  function renderRepairBrief(rb) {
    var btn = $("btnCopyRepairBrief");
    var visible = !!(rb && rb.prompt_markdown);
    $("hero").classList.toggle("has-brief", visible);
    btn.classList.toggle("hidden", !visible);
    btn.onclick = null;
    if (!visible) return;
    btn.setAttribute("data-status", rb.status);
    btn.title = rb.disclaimer_zh;
    var label = $("repairBriefLabel");
    label.textContent = "复制画板返工单";
    $("repairBriefCounts").textContent = "P0 " + rb.p0_count + " · P1 " + rb.p1_count;
    btn.onclick = function copyBrief() {
      PB.copyText(rb.prompt_markdown, "画板返工单已复制", function () {
        if (btn.onclick !== copyBrief) return;
        label.textContent = "已复制 ✓";
        setTimeout(function () {
          if (btn.onclick === copyBrief) label.textContent = "复制画板返工单";
        }, 1600);
      });
    };
  }

  function pcbRiskCounts(data) {
    var layout = data.layout_check;
    if (!layout || !layout.has_pcb || layout.pcb_skipped || data.analysis.pcb_skipped) return [0, 0];
    var brief = data.repair_brief || {};
    var deep = layout.deep_check || {};
    var issues = (layout.issues || []).concat(deep.enabled === false ? [] : deep.issues || []);
    function count(key, rows, blocking) {
      // 返工单还包含原理图与引脚约束，条目有来源时只统计 PCB。
      if (Array.isArray(rows)) return rows.filter(function (it) {
        return !it.source || /^pcb(?:_|$)/.test(it.source);
      }).length;
      if (Number.isInteger(brief[key])) return brief[key];
      if (Number.isInteger(layout[key])) return layout[key];
      if (layout.issue_counts && Number.isInteger(layout.issue_counts[key])) return layout.issue_counts[key];
      return issues.filter(function (it) {
        return blocking ? it.severity === "error" : it.severity === "warning";
      }).length;
    }
    return [count("p0_count", brief.p0_blockers, true), count("p1_count", brief.p1_warnings, false)];
  }

  function renderCheckPage() {
    var incomplete = PB.isIncompleteProject();
    $("p-check").classList.toggle("orphan-mode", incomplete);
    $("orphanCard").classList.toggle("hidden", !incomplete);
    PB.renderPinoutPreviewPanel();

    var data = S.analyzeData;
    var ana = data && data.analysis;
    PB.renderRepairBrief(data && data.repair_brief);

    if (!ana) {
      $("heroDetails").innerHTML = '<div class="hero-line"><b class="hero-name">尚未加载工程</b></div>';
      $("heroChips").innerHTML = '<span class="chip">请从左上角下拉选择公开样例或打开本地工程</span>';
      $("heroKpis").innerHTML = '<div class="kpi"><b>—</b><span>器件</span></div><div class="kpi"><b>—</b><span>网络</span></div><div class="kpi"><b>—</b><span>层板</span></div>';
      $("diagList").innerHTML = '<div class="empty"><b>还没有可诊断的内容</b>选择一个工程后将自动读取原理图网表并执行体检。</div>';
      $("canvasBox").innerHTML = '<div class="empty" style="border:0;background:transparent"><b>暂无坐标数据</b></div>';
      $("canvasTip").textContent = "";
      PB.updateSyncButton();
      $("savingCard").innerHTML = "";
      PB.renderPinReviewPanel();
      return;
    }

    if (incomplete) {
      renderIncompleteGuide(ana);
      PB.renderPinReviewPanel();
      return;
    }

    // 1. 顶部结论卡
    var mcu = ana.mcu;
    var gen = S.generateData;
    var ver = gen && gen.verification;
    var syn = gen && gen.syntax_check;
    var cards = data.diagnostics_cards || [];
    var badN = cards.filter(function (c) { return c.severity === "bad"; }).length;
    var warnN = cards.filter(function (c) { return c.severity === "warn"; }).length;

    var vChip = !gen ? '<span class="chip">— 待核对引脚</span>'
      : (gen.blocked ? '<span class="chip bad">✕ 门禁已阻断生成</span>'
        : (ver && ver.ok ? '<span class="chip ok">✓ ' + ver.checked_pins + "/" + ver.expected_signal_pins + " 引脚已核对</span>"
          : '<span class="chip bad">✕ 引脚核对未通过</span>'));
    var cChip = !syn ? "" : (syn.ok
      ? '<span class="chip ok">✓ 编译通过' + (syn.compiler ? " (" + esc(syn.compiler) + ")" : "") + "</span>"
      : '<span class="chip bad">✕ 编译未通过</span>');
    var iChip = badN ? '<span class="chip bad">阻断 ' + badN + " 条 · 建议 " + warnN + " 条</span>"
      : (warnN ? '<span class="chip warn">阻断 0 条 · 建议 ' + warnN + " 条</span>"
        : '<span class="chip ok">未发现电路风险</span>');
    var pcbChip = ana.pcb_skipped ? '<span class="chip">无 .epcb2 · 已跳过 PCB 检查</span>' : "";
    var [p0, p1] = pcbRiskCounts(data);
    var pcbAlert = badN === 0 && warnN === 0 && (p0 > 0 || p1 > 0);
    if (pcbAlert) {
      iChip = '<span class="chip ok">原理图网表 0 告警</span>';
      pcbChip = (p0 ? '<span class="chip bad">PCB 阻断' : '<span class="chip warn">PCB 风险') +
        " P0 " + p0 + " 项 · P1 " + p1 + " 项</span>";
    }

    var cands = ana.mcu_candidates || [];
    var editRow = "";
    if (S.mcuEdit) {
      var opts = cands.map(function (c) {
        var sel = mcu && c.designator === mcu.designator ? " selected" : "";
        return '<option value="' + esc(c.designator) + '"' + sel + ">" + esc(c.designator) + " · " + esc(c.name || "未命名") + " (" + c.total_pins + "脚)</option>";
      }).join("");
      editRow = '<div class="mcu-edit">' +
        (cands.length ? '<select class="select" id="mcuSel">' + opts + "</select>"
          : '<input class="input" id="mcuSel" style="height:36px;width:160px" placeholder="输入位号如 U1">') +
        '<button class="btn sm" id="mcuOk" type="button">确定</button>' +
        '<button class="btn ghost sm" id="mcuCancel" type="button">取消</button></div>';
    }

    var mcuLine = mcu
      ? '<span class="hero-mcu">主控 ' + esc(mcu.designator) + " (" + esc(mcu.name || "未知型号") + ")</span>" +
        (mcu.manual_override ? '<span class="chip ink">已手动指定</span>' : "")
      : '<span class="hero-mcu">未自动识别主控</span>';

    $("heroDetails").innerHTML =
      '<div class="hero-line"><b class="hero-name">' + esc(PB.projectDisplayName(ana)) + "</b>" +
        mcuLine +
        '<button class="btn ok sm" id="btnMcu" type="button">换主控</button>' +
      "</div>" + editRow;
    $("heroChips").innerHTML = vChip + cChip + iChip + pcbChip + l4Badge(gen);
    $("heroKpis").innerHTML =
      '<div class="kpi"><b>' + ana.component_count + "</b><span>器件</span></div>" +
      '<div class="kpi"><b>' + ana.net_count + "</b><span>网络</span></div>" +
      '<div class="kpi"><b>' + (ana.pcb_layers !== null && ana.pcb_layers !== undefined ? ana.pcb_layers : "—") + "</b><span>层板</span></div>";

    if ($("btnMcu")) $("btnMcu").onclick = function () { S.mcuEdit = true; PB.renderCheckPage(); };
    if ($("mcuCancel")) $("mcuCancel").onclick = function () { S.mcuEdit = false; PB.renderCheckPage(); };
    if ($("mcuOk")) $("mcuOk").onclick = function () {
      var val = $("mcuSel").value.trim();
      if (!val) return;
      S.mcuOverride = val;
      S.mcuEdit = false;
      PB.loadProject(S.projectPath, val);
    };

    // 2. 诊断列表
    $("diagCount").textContent = pcbAlert ? "原理图 0 条 · PCB P0 " + p0 + " 项 / P1 " + p1 + " 项" :
      "阻断 " + badN + " 条 · 建议 " + warnN + " 条";
    var diagnostics = "";
    if (pcbAlert) {
      diagnostics = '<article class="diag pcb-alert ' + (p0 ? "bad" : "warn") +
        '"><strong>原理图网表无异常，但 PCB 检出 ' + p0 + ' 项 P0 阻断 / ' + p1 +
        ' 项 P1 风险</strong><p>请前往左侧「图面体检」查看定位图。</p>' +
        '<button type="button" class="btn ghost sm" data-open-pcb>查看 PCB 图面</button></article>';
    } else if (!cards.length) {
      diagnostics = '<div class="empty"><b>没有发现问题</b>当前工程原理图拓扑与网表检查全部通过。</div>';
    }
    if (cards.length) {
      diagnostics += cards.map(function (it) {
        var chip = it.severity === "bad" ? '<span class="chip bad">阻断</span>'
          : (it.severity === "info" ? '<span class="chip">提示</span>' : '<span class="chip warn">建议</span>');
        var active = S.locateId === it.id ? " active" : "";
        return '<article class="diag' + active + '" tabindex="0" data-diag="' + esc(it.id) + '" data-part="' + esc(it.target_part || "") + '" data-sev="' + esc(it.severity) + '">' +
          '<div class="diag-top">' + chip + "<h3>" + esc(it.title) + "</h3></div>" +
          "<p>" + esc(it.why) + "</p>" +
          pcbMismatchNotice(it, ana.pcb_consistency) +
          '<p class="fix"><b>怎么改</b>' + esc(it.fix) + "</p>" +
          '<div class="diag-foot"><span class="mono">' + esc(it.meta) + "</span>" +
            (it.target_part ? '<button class="btn ghost sm" data-locate="' + esc(it.id) + '" data-part="' + esc(it.target_part) + '" type="button">定位</button>' : "") +
          "</div></article>";
      }).join("");
    }

    $("diagList").innerHTML = diagnostics;

    // 3. 右栏真实坐标画布定位预览
    PB.renderCheckCanvasArea();

    // 4. 嘉立创贴片省钱摘要
    var smt = data.smt_summary || { basic_count: 0, extended_count: 0, other_count: 0, total_count: 0, extended_items: [] };
    var total = Math.max(1, smt.total_count);
    var pa = Math.round(smt.basic_count / total * 100);
    var pb = Math.round(smt.extended_count / total * 100);
    var rowsHtml = (smt.extended_items || []).map(function (r) {
      return '<tr><td class="mono">' + esc(r.designator) + '</td><td class="mono">' + esc(r.name) +
        "</td><td>" + esc(r.footprint) + "</td><td>" + esc(r.current_class) + "</td><td>" + esc(r.suggestion) + "</td></tr>";
    }).join("");

    $("savingCard").innerHTML =
      '<div class="card-head"><h2>嘉立创贴片省钱摘要</h2><span class="sub">按工程真实 BOM 统计</span></div>' +
      '<div class="stack"><i class="a" style="width:' + pa + '%"></i><i class="b" style="width:' + pb + '%"></i><i class="c" style="width:' + Math.max(0, 100 - pa - pb) + '%"></i></div>' +
      '<div class="legend">' +
        '<div><span class="sw" style="background:var(--ink)"></span>基础库 <b>' + smt.basic_count + "</b> 个 · 直接贴</div>" +
        '<div><span class="sw" style="background:var(--bar-b)"></span>扩展库 <b>' + smt.extended_count + "</b> 个 · 需换料费</div>" +
        (smt.other_count ? '<div><span class="sw" style="background:var(--line)"></span>未标注 <b>' + smt.other_count + "</b> 个</div>" : "") +
      "</div>" +
      '<div class="advice"><div class="t">换料建议</div>' +
        '<div class="d">' + (smt.extended_count > 0
          ? "当前工程有 <b>" + smt.extended_count + "</b> 颗扩展库器件，若替换为立创基础库同规格阻容，可省下贴片换料费。"
          : "当前未检测到需要额外换料费的扩展库器件。") + "</div>" +
        (rowsHtml ? '<div style="margin-top:10px"><button class="btn ghost sm" id="btnSwap" type="button">查看扩展库明细</button></div>' +
          '<div class="hidden" id="swapBox"><table class="tbl"><thead><tr><th>位号</th><th>型号/值</th><th>封装</th><th>当前库别</th><th>建议</th></tr></thead><tbody>' + rowsHtml + "</tbody></table></div>" : "") +
      "</div>";

    if ($("btnSwap")) {
      $("btnSwap").onclick = function () {
        var box = $("swapBox");
        var hidden = box.classList.toggle("hidden");
        this.textContent = hidden ? "查看扩展库明细" : "收起扩展库明细";
      };
    }

    PB.renderPinReviewPanel();
  }

  function renderPinoutPreviewPanel() {
    var panel = $("pinoutPreviewPanel");
    if (!panel) return;
    var data = S.analyzeData;
    var preview = data && data.pinout_preview;
    var stage = $("pinoutPreviewStage"), detail = $("pinoutPreviewDetail");
    var hidden = !data || !data.analysis || PB.isIncompleteProject();
    panel.classList.toggle("hidden", hidden);
    if (hidden) {
      stage.innerHTML = detail.innerHTML = "";
      return;
    }
    var toggle = $("btnPinoutPreviewToggle");
    function setOpen(open) {
      S.pinoutPreviewOpen = open;
      toggle.setAttribute("aria-expanded", String(open));
      toggle.textContent = open ? "收起预演" : "展开预演";
      $("pinoutPreviewBody").classList.toggle("hidden", !open);
    }
    toggle.onclick = function () { setOpen(!S.pinoutPreviewOpen); };
    setOpen(S.pinoutPreviewOpen);
    var badge = $("pinoutPreviewBadge"), stats = $("pinoutPreviewStats");
    $("pinoutPreviewDisclaimer").textContent = (preview && preview.disclaimer_zh) || "";
    var items = (preview && preview.items) || [];
    var ready = !!(preview && preview.available && items.length);
    detail.classList.toggle("hidden", !ready);
    stage.classList.toggle("is-empty", !ready);
    if (!ready) {
      badge.className = "chip";
      badge.textContent = "暂无预演";
      stats.innerHTML = detail.innerHTML = "";
      stage.textContent = (preview && preview.reason_zh) || "暂无主控引脚连接数据。";
      return;
    }
    var counts = preview.stats;
    badge.className = "chip" + (counts.l4_risk_count ? " warn" : "");
    badge.textContent = counts.l4_risk_count ? counts.l4_risk_count + " 脚需复核" : "逻辑连接";
    stats.innerHTML = [["已连信号", counts.total_signals], ["外设 / GPIO", counts.peripheral_count],
      ["总线", counts.bus_count], ["专用保护", counts.protected_count], ["提醒 / 风险", counts.l4_risk_count]]
      .map(function (pair) { return '<span class="chip">' + pair[0] + " " + esc(pair[1]) + "</span>"; }).join("");
    // Only the local SVG renderer supplies markup. All schematic labels below are escaped separately.
    stage.innerHTML = preview.svg;
    var nodes = stage.querySelectorAll("[data-pin-num]");
    function selectPin(item) {
      S.pinoutSelectedPin = item.pin_num;
      nodes.forEach(function (node, i) {
        node.classList.toggle("is-selected", items[i] === item);
        node.setAttribute("aria-pressed", String(items[i] === item));
      });
      var part = item.target_part;
      var tone = item.severity === "error" ? "bad" : item.severity === "warning" ? "warn" : "";
      detail.innerHTML = '<div><span class="chip ' + tone + '">' + esc(item.role_zh) + '</span> <b>' +
        esc(item.pin_num + " · " + item.pin_name) + '</b></div><samp>' + esc(item.net_name) +
        '</samp><strong>' + esc(item.behavior_zh) + '</strong><p>' + esc(item.detail_zh) +
        '</p><code>' + esc(item.macro_hint) + '</code><p>' + esc(item.action_hint_zh) + '</p>' +
        (part ? '<button type="button" class="btn ghost sm" id="btnPinoutLocate">画布定位 ' + esc(part) + '</button>' : "");
      var locate = $("btnPinoutLocate");
      if (locate && part) locate.onclick = function () {
        S.locateId = null;
        S.locatePart = part;
        PB.updateCheckLocateVisuals();
        var canvas = $("canvasBox");
        if (canvas.scrollIntoView) canvas.scrollIntoView({ block: "center" });
      };
    }
    nodes.forEach(function (node, i) {
      node.onclick = function () { selectPin(items[i]); };
      node.onkeydown = function (event) {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          selectPin(items[i]);
        }
      };
    });
    selectPin(items.find(function (item) { return item.pin_num === S.pinoutSelectedPin; }) ||
      items.find(function (item) { return item.category === "forbidden" || item.category === "warning"; }) || items[0]);
  }

  function renderPinReviewPanel() {
    var panel = $("pinReviewPanel");
    if (!panel) return;
    var pr = S.analyzeData && S.analyzeData.pin_review;
    var rows = (pr && pr.rows) || [];
    if (!S.analyzeData || PB.isIncompleteProject() || !rows.length) {
      panel.classList.add("hidden");
      return;
    }
    panel.classList.remove("hidden");
    var sum = pr.summary || {};
    var pending = Number(sum.pending_count || 0);
    var reconfirm = Number(sum.changed_reconfirm_count || 0);
    var overridden = Number(sum.user_overridden_count || 0);
    var badge = $("pinReviewBadge");
    if (badge) {
      if (reconfirm > 0) {
        badge.className = "chip bad";
        badge.textContent = "改版需重确认 " + reconfirm + " 项 · 共 " + (sum.total || rows.length) + " 脚";
      } else if (pending > 0) {
        badge.className = "chip warn";
        badge.textContent = "待核验 " + pending + " 项 · 已确认 " + overridden + " 项";
      } else {
        badge.className = "chip ok";
        badge.textContent = "无待处理疑点 · 共 " + (sum.total || rows.length) + " 脚";
      }
    }
    var body = $("pinReviewBody");
    var tog = $("btnPinReviewToggle");
    if (body) body.classList.toggle("hidden", !S.pinReviewOpen);
    if (tog) {
      tog.setAttribute("aria-expanded", S.pinReviewOpen ? "true" : "false");
      tog.textContent = S.pinReviewOpen ? "收起表格" : "展开表格";
    }
    var seg = $("pinReviewFilterSeg");
    if (seg) {
      Array.prototype.forEach.call(seg.querySelectorAll("button"), function (btn) {
        btn.classList.toggle("active", btn.getAttribute("data-prfilter") === S.pinReviewFilter);
      });
    }
    if (!S.pinReviewOpen) return;

    var shown = S.pinReviewFilter === "pending"
      ? rows.filter(function (r) {
          return r.review_status === "changed_reconfirm" ||
            r.review_status === "needs_polarity" ||
            r.review_status === "needs_mux_review" ||
            r.user_overridden ||
            r.exclude_bringup;
        })
      : rows;

    var wrap = $("pinReviewTableWrap");
    if (!wrap) return;
    if (!shown.length) {
      wrap.innerHTML = '<div class="pr-empty">当前筛选下没有待核验引脚，可点击上方「全部引脚」查看完整映射。</div>';
      return;
    }

    var roleOpts = (pr.allowed_roles || ["GPIO", "LED", "BUTTON", "I2C", "SPI", "UART", "PWM", "ADC", "USB", "CAN", "RESET_BOOT", "CLOCK", "SWD", "RF", "ANALOG", "OTHER"]);
    var polLabels = { ACTIVE_LOW: "低有效", ACTIVE_HIGH: "高有效", UNKNOWN: "未知" };
    var stMeta = {
      changed_reconfirm: { cls: "bad", text: "改版重确认" },
      needs_polarity: { cls: "warn", text: "极性待确认" },
      needs_mux_review: { cls: "warn", text: "复用待核验" },
      user_confirmed: { cls: "ok", text: "已人工确认" },
      confirmed: { cls: "ok", text: "已识别" }
    };

    var trs = shown.map(function (r) {
      var draft = S.pinReviewDraft[r.pin_num] || {};
      var curRole = draft.role !== undefined ? draft.role : r.role;
      var curPol = draft.active_polarity !== undefined ? draft.active_polarity : r.active_polarity;
      var curExcl = draft.exclude_bringup !== undefined ? draft.exclude_bringup : !!r.exclude_bringup;
      var roleSel = '<select class="pr-select" data-pr-role="' + esc(r.pin_num) + '">' +
        roleOpts.map(function (ro) {
          return '<option value="' + esc(ro) + '"' + (ro === curRole ? " selected" : "") + ">" + esc(ro) + "</option>";
        }).join("") + "</select>";
      var polSel = '<select class="pr-select" data-pr-pol="' + esc(r.pin_num) + '">' +
        ["ACTIVE_LOW", "ACTIVE_HIGH", "UNKNOWN"].map(function (po) {
          return '<option value="' + esc(po) + '"' + (po === curPol ? " selected" : "") + ">" + esc(polLabels[po]) + "</option>";
        }).join("") + "</select>";
      var st = stMeta[r.review_status] || { cls: "", text: r.review_status };
      var staleLine = r.stale_reason_zh ? '<div class="pr-stale">' + esc(r.stale_reason_zh) + "</div>" : "";
      return '<tr>' +
        '<td class="mono">' + esc(r.pin_num) + "</td>" +
        '<td class="mono">' + esc(r.pin_name) + "</td>" +
        '<td class="mono">' + esc(r.net) + staleLine + "</td>" +
        "<td>" + roleSel + "</td>" +
        "<td>" + polSel + "</td>" +
        '<td><label class="pr-chk"><input type="checkbox" data-pr-excl="' + esc(r.pin_num) + '"' + (curExcl ? " checked" : "") + "> 排除</label></td>" +
        '<td><span class="chip ' + esc(st.cls) + '">' + esc(st.text) + "</span></td>" +
        '<td>' + (r.target_part ? '<button class="link sm-link" type="button" data-pr-locate="' + esc(r.target_part) + '">定位</button>' : "—") + "</td>" +
      "</tr>";
    }).join("");

    wrap.innerHTML =
      '<table class="pr-table"><thead><tr>' +
      "<th>脚号</th><th>引脚名</th><th>网络</th><th>功能角色</th><th>有效电平</th><th>自检</th><th>状态</th><th>画布</th>" +
      "</tr></thead><tbody>" + trs + "</tbody></table>";
  }

  function collectPinReviewEntries() {
    var pr = S.analyzeData && S.analyzeData.pin_review;
    var rows = (pr && pr.rows) || [];
    var out = [];
    rows.forEach(function (r) {
      var draft = S.pinReviewDraft[r.pin_num];
      var hasDraft = !!draft;
      var role = hasDraft && draft.role !== undefined ? draft.role : r.role;
      var pol = hasDraft && draft.active_polarity !== undefined ? draft.active_polarity : r.active_polarity;
      var excl = hasDraft && draft.exclude_bringup !== undefined ? !!draft.exclude_bringup : !!r.exclude_bringup;
      if (hasDraft || r.user_overridden || excl) {
        out.push({
          pin_num: r.pin_num,
          role: role,
          active_polarity: pol,
          exclude_bringup: excl,
          confirmed: hasDraft || !!r.user_overridden
        });
      }
    });
    return out;
  }

  function renderIncompleteGuide(ana) {
    var health = ana.project_health || {};
    var checklist = ana.file_checklist || [];
    var rows = checklist.map(function (item) {
      var cls = item.exists ? "frow" : (item.required ? "frow miss" : "frow");
      var badge = item.exists
        ? '<span class="chip ok">✓ 已找到' + (item.count > 1 ? " (" + item.count + ")" : "") + "</span>"
        : (item.required ? '<span class="chip bad">✕ 当前缺失</span>' : '<span class="chip">可选 · 未含</span>');
      var ico = item.label.indexOf("/") >= 0 ? "📁" : "📄";
      return '<div class="' + cls + '"><span class="fi">' + ico + '</span><span class="nm">' + esc(item.label) +
        '</span><span class="ds">' + esc(item.desc) + "</span>" + badge + "</div>";
    }).join("");

    $("orphanCard").innerHTML =
      '<div class="guide-top">' +
        '<svg viewBox="0 0 56 56"><path d="M6 17a4 4 0 0 1 4-4h10.5l4.5 5H46a4 4 0 0 1 4 4v19a4 4 0 0 1-4 4H10a4 4 0 0 1-4-4z" fill="var(--warn-soft)" stroke="var(--warn)" stroke-width="1.6" stroke-linejoin="round"/>' +
        '<circle cx="40" cy="38" r="9.5" fill="var(--card)" stroke="var(--warn)" stroke-width="1.6"/>' +
        '<path d="M40 32.4v7.2" stroke="var(--warn)" stroke-width="1.9" stroke-linecap="round"/><circle cx="40" cy="42.6" r="1.2" fill="var(--warn)"/></svg>' +
        "<h2>" + esc(health.is_orphan_index ? "只找到工程索引，缺少配套的原理图目录" : "工程文件不完整，无法读取原理图") + "</h2>" +
        '<p class="lead">' + esc(health.summary_zh || "你选中的目录缺少配套的 sch/*/*.esch2 原理图文件。别担心，这不是你的电路或主控识别问题。") + "</p>" +
      "</div>" +
      '<div class="gstep"><div class="st"><span class="n">1</span>硬盘真实文件检查清单</div>' +
        '<div class="folder"><div class="folder-bar"><span>📁</span>' + esc(ana.project_root || "") + "</div>" +
        '<div class="folder-body">' + rows + "</div></div></div>" +
      '<div class="gstep"><div class="st"><span class="n">2</span>怎么解决</div>' +
        '<div class="sd">请重新选择包含完整 <code>.eprj3</code> 与 <code>sch/</code> 文件夹的工程目录，或在嘉立创EDA专业版里打开该工程。</div></div>' +
      '<div class="guide-foot">' +
        '<button class="btn" id="orphanOpen" type="button">选择完整工程文件夹</button>' +
        (S.examples && S.examples.length ? '<button class="btn ghost" id="orphanFallback" type="button">切回公开样例 ' + esc(S.examples[0].name) + "</button>" : "") +
      "</div>";

    $("orphanOpen").onclick = function (e) { PB.openPathModal(e); };
    if ($("orphanFallback")) {
      $("orphanFallback").onclick = function () {
        PB.loadProject(S.examples[0].path);
      };
    }
  }

  function checkMcuRef() {
    var ana = S.analyzeData && S.analyzeData.analysis;
    return ana && ana.mcu ? ana.mcu.designator : null;
  }

  function checkHasFindings() {
    return !!((S.analyzeData && S.analyzeData.diagnostics_cards) || []).length;
  }

  function isCheckMcu(part) {
    var ref = checkMcuRef();
    return !!(part && ref && part === ref);
  }

  function getEdaSyncAvailability() {
    if (S.projectLoading || !S.analyzeData) {
      return { canAutoSync: false, canManualSync: false, mode: "pending", tip: "工程分析尚未就绪" };
    }
    var eda = (S.status && S.status.eda) || {};
    var cap = (S.analyzeData && S.analyzeData.client_sync_capability) || null;
    if (!eda.cli_found) {
      return {
        canAutoSync: false,
        canManualSync: false,
        mode: "no_cli",
        tip: "未检测到本机嘉立创EDA客户端，已在工作台画布预览定位"
      };
    }
    if (cap && cap.supported === false) {
      return {
        canAutoSync: false,
        canManualSync: false,
        mode: "offline_sample",
        tip: cap.reason || "当前工程为离线样例或归档，仅支持工作台画布预览定位"
      };
    }
    if (eda.connected) {
      return {
        canAutoSync: true,
        canManualSync: true,
        mode: "connected",
        tip: "将高亮同步到嘉立创真实画布"
      };
    }
    return {
      canAutoSync: false,
      canManualSync: true,
      mode: "standby",
      tip: "点击可在嘉立创客户端打开当前工程并定位高亮"
    };
  }

  function renderCheckCanvasArea() {
    var data = S.analyzeData;
    var ana = data && data.analysis;
    if (!ana) return;
    var cards = data.diagnostics_cards || [];
    var mcu = ana.mcu;
    var tones = {};
    var focusPart = null;
    if (S.locatePart) {
      var curCard = cards.find(function (c) { return c.id === S.locateId; });
      var tone = curCard ? (curCard.severity === "bad" ? "bad" : "warn") : "ok";
      tones[S.locatePart] = tone;
      focusPart = S.locatePart;
      var avail = PB.getEdaSyncAvailability();
      var suffix = avail.canAutoSync ? "" : "（工作台画布预览）";
      $("canvasTip").textContent = "已定位：" + S.locatePart + (curCard ? " · " + curCard.title : " · 器件高亮") + suffix;
    } else {
      var [pcbP0, pcbP1] = pcbRiskCounts(data);
      $("canvasTip").textContent = cards.length
        ? "点左边诊断的「定位」，或点击画布中的异常器件，即可在预览中聚焦。"
        : ((pcbP0 > 0 || pcbP1 > 0)
          ? "原理图网表无异常；PCB 风险请前往左侧「图面体检」查看定位图。"
          : "当前工程未发现电路异常，无需定位或高亮故障器件。");
    }
    var preview = ana.layout_preview || { components: [], wires: [], bounds: {} };
    if (!(preview.components || []).length) {
      $("canvasBox").innerHTML = '<div class="empty" style="border:0;background:transparent"><b>暂无可绘制器件坐标</b></div>';
    } else {
      $("canvasBox").innerHTML = PB.renderBoardSvg(preview, tones, PB.projectDisplayName(ana) + " · " + (mcu ? mcu.name : "无主控"), "cvSvg", focusPart) +
        '<button class="cv-reset hidden" id="cvReset" type="button">复位视图</button>';
      var focusRect = focusPart && LAYOUT_CACHE.cvSvg ? LAYOUT_CACHE.cvSvg[focusPart] : null;
      PB.animateViewBox("cvSvg", focusRect ? PB.focusBoxForRect(focusRect) : DEFAULT_VB, "cvReset");
    }
    PB.updateSyncButton();
  }

  function updateCheckLocateVisuals() {
    Array.prototype.forEach.call($("diagList").querySelectorAll(".diag[data-diag]"), function (el) {
      el.classList.toggle("active", el.getAttribute("data-diag") === S.locateId);
    });
    PB.renderCheckCanvasArea();
  }

  function updateSyncButton() {
    var btn = $("btnSync");
    if (!btn || S.syncing) return;
    var hasFindings = checkHasFindings();
    var mcuStatic = isCheckMcu(S.locatePart) && !hasFindings;
    var avail = PB.getEdaSyncAvailability();
    var boundaryOff = !avail.canManualSync;
    var off = PB.isIncompleteProject() || !S.locatePart || mcuStatic || boundaryOff;
    btn.classList.remove("ok");
    btn.classList.toggle("is-off", off);
    if (mcuStatic) {
      btn.title = "当前无异常器件需要高亮（主控仅作静态标识）";
      btn.textContent = "同步到嘉立创画布";
    } else if (!avail.canManualSync) {
      btn.title = avail.tip;
      btn.textContent = "仅画布预览";
    } else if (!hasFindings && !S.locatePart) {
      btn.title = "当前工程未发现电路异常，无需同步高亮故障器件";
      btn.textContent = "同步到嘉立创画布";
    } else if (!S.locatePart) {
      btn.title = "先点左边诊断「定位」，或点击画布中的异常器件";
      btn.textContent = "同步到嘉立创画布";
    } else {
      btn.title = avail.tip;
      btn.textContent = "同步到嘉立创画布";
    }
  }

  function bindCheckEvents() {
    if ($("btnPinReviewToggle")) {
      $("btnPinReviewToggle").addEventListener("click", function () {
        S.pinReviewOpen = !S.pinReviewOpen;
        PB.renderPinReviewPanel();
      });
    }
    if ($("pinReviewFilterSeg")) {
      $("pinReviewFilterSeg").addEventListener("click", function (e) {
        var btn = e.target.closest("button[data-prfilter]");
        if (!btn) return;
        S.pinReviewFilter = btn.getAttribute("data-prfilter") || "pending";
        S.pinReviewOpen = true;
        PB.renderPinReviewPanel();
      });
    }
    if ($("pinReviewTableWrap")) {
      $("pinReviewTableWrap").addEventListener("change", function (e) {
        var rPin = e.target.getAttribute("data-pr-role");
        var pPin = e.target.getAttribute("data-pr-pol");
        var xPin = e.target.getAttribute("data-pr-excl");
        if (rPin) {
          S.pinReviewDraft[rPin] = Object.assign({}, S.pinReviewDraft[rPin], { role: e.target.value });
        } else if (pPin) {
          S.pinReviewDraft[pPin] = Object.assign({}, S.pinReviewDraft[pPin], { active_polarity: e.target.value });
        } else if (xPin) {
          S.pinReviewDraft[xPin] = Object.assign({}, S.pinReviewDraft[xPin], { exclude_bringup: !!e.target.checked });
        }
      });
      $("pinReviewTableWrap").addEventListener("click", function (e) {
        var locBtn = e.target.closest("[data-pr-locate]");
        if (!locBtn) return;
        var part = locBtn.getAttribute("data-pr-locate");
        if (part) {
          S.locatePart = part;
          S.locateId = null;
          PB.renderCheckCanvasArea();
          PB.toast("已在画布预览定位 " + part);
        }
      });
    }
    function applyPinOverridesAndRegenerate(entries, reset) {
      if (!S.projectPath) return;
      var reqSeq = ++S.overrideGenSeq, reqLoadSeq = S.loadSeq, reqPath = S.projectPath;
      function current() {
        return reqSeq === S.overrideGenSeq && reqLoadSeq === S.loadSeq && reqPath === S.projectPath;
      }
      Api.savePinOverrides(reqPath, entries, reset, S.mcuOverride).then(function (res) {
        if (!current()) return;
        ++S.halSeq;
        S.halSwitching = false;
        var reqConfigVersion = (res && res.config_version) || "";
        if (S.analyzeData) S.analyzeData.pin_review = res.pin_review;
        if (S.analyzeData && S.analyzeData.pinout_preview) {
          var snapshot = S.analyzeData;
          snapshot.pinout_preview = { reason_zh: "正在刷新引脚连接…" };
          Api.analyze(reqPath, S.mcuOverride, false, null).then(function (fresh) {
            if (!current() || snapshot !== S.analyzeData) return;
            snapshot.pinout_preview = fresh.pinout_preview;
            PB.renderPinoutPreviewPanel();
          }).catch(function () {
            if (!current() || snapshot !== S.analyzeData) return;
            snapshot.pinout_preview = { reason_zh: "预演刷新失败，请重新体检。" };
            PB.renderPinoutPreviewPanel();
          });
        }
        S.pinReviewDraft = {};
        S.configVersion = reqConfigVersion;
        S.generateData = null;
        S.renderedFile = null;
        var staleMsg = (reset ? "引脚配置已重置" : "引脚配置已变更") + "，旧 AI 生成代码已失效，如需 AI 版本请重新生成";
        var invalidated = PB.invalidateLlmArtifacts(staleMsg);
        PB.renderCheckPage();
        PB.renderCodePage();
        return Api.generate(reqPath, S.mcuOverride, false, false).then(function (genRes) {
          if (!current() || reqConfigVersion !== S.configVersion) return;
          S.generateData = genRes;
          S.configVersion = genRes.config_version || reqConfigVersion || "";
          S.renderedFile = null;
          PB.renderCheckPage();
          PB.renderCodePage();
          var msg = (reset ? "已恢复自动识别" : "已保存引脚确认") + "并重新生成代码";
          if (invalidated || res.ai_cache_invalidated || genRes.ai_cache_invalidated) {
            PB.toast(msg + "；旧 AI 生成代码已失效，如需 AI 版本请重新生成", "warn");
          } else {
            PB.toast(msg);
          }
        }).catch(function () {
          if (!current() || reqConfigVersion !== S.configVersion) return;
          S.generateData = null;
          S.llmStatusKind = "bad";
          S.llmStatusText = "引脚配置已更新但代码重新生成失败，旧代码已作废，请重试生成后再导出";
          PB.renderCheckPage();
          PB.renderCodePage();
          PB.toast(S.llmStatusText, "bad");
        });
      }).catch(function (err) {
        if (!current()) return;
        PB.toast(err.message || (reset ? "重置引脚确认失败" : "保存引脚确认失败"), "bad");
      });
    }
    if ($("btnPinReviewSave")) {
      $("btnPinReviewSave").addEventListener("click", function () {
        applyPinOverridesAndRegenerate(collectPinReviewEntries(), false);
      });
    }
    if ($("btnPinReviewReset")) {
      $("btnPinReviewReset").addEventListener("click", function () {
        applyPinOverridesAndRegenerate([], true);
      });
    }

    // 诊断 ↔ 画布预览双向联动
    $("diagList").addEventListener("click", function (e) {
      if (e.target.closest("[data-open-pcb]")) return openPcbLayout();
      var b = e.target.closest("[data-locate]");
      if (!b) return;
      var nextId = b.getAttribute("data-locate");
      if (S.locateId === nextId) {
        S.locateId = null;
        S.locatePart = null;
        PB.updateCheckLocateVisuals();
        PB.toast("已取消定位");
        return;
      }
      S.locateId = nextId;
      S.locatePart = b.getAttribute("data-part");
      PB.updateCheckLocateVisuals();
      var avail = PB.getEdaSyncAvailability();
      if (!S.syncing && avail.canAutoSync && S.projectPath && !PB.isIncompleteProject() && S.locatePart) {
        PB.syncToEda({ components: [S.locatePart] }, S.projectPath, { button: $("btnSync"), silentOffline: true });
      } else {
        PB.toast("已定位到 " + S.locatePart + (avail.canManualSync ? "" : "（工作台离线预览）"));
      }
    });
    $("diagList").addEventListener("mouseover", function (e) {
      var card = e.target.closest(".diag");
      if (!card || (e.relatedTarget && card.contains(e.relatedTarget))) return;
      var pid = card.getAttribute("data-part");
      if (!pid) return;
      var node = $("canvasBox").querySelector('[data-part="' + pid + '"]');
      if (node) node.classList.add("pre");
    });
    $("diagList").addEventListener("mouseout", function (e) {
      var card = e.target.closest(".diag");
      if (!card || (e.relatedTarget && card.contains(e.relatedTarget))) return;
      var pid = card.getAttribute("data-part");
      if (!pid) return;
      var node = $("canvasBox").querySelector('[data-part="' + pid + '"]');
      if (node) node.classList.remove("pre");
    });
    $("canvasBox").addEventListener("click", function (e) {
      if (e.target.closest("#cvReset")) {
        PB.animateViewBox("cvSvg", DEFAULT_VB, "cvReset");
        return;
      }
      var node = e.target.closest("[data-part]");
      if (!node) return;
      var pid = node.getAttribute("data-part");
      var cards = (S.analyzeData && S.analyzeData.diagnostics_cards) || [];
      var match = cards.find(function (c) { return c.target_part === pid; });
      if (isCheckMcu(pid) && !match) {
        PB.toast("主控为静态标识，未加入高亮选择", "warn");
        return;
      }
      var nextId = match ? match.id : null;
      if (S.locatePart === pid && S.locateId === nextId) {
        S.locatePart = null;
        S.locateId = null;
        PB.updateCheckLocateVisuals();
        PB.toast("已取消定位");
        return;
      }
      S.locatePart = pid;
      S.locateId = nextId;
      PB.updateCheckLocateVisuals();
      if (match) {
        var cardEl = document.querySelector('#diagList .diag[data-diag="' + match.id + '"]');
        if (cardEl) cardEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      var avail = PB.getEdaSyncAvailability();
      if (!S.syncing && avail.canAutoSync && S.projectPath && !PB.isIncompleteProject()) {
        PB.syncToEda({ components: [pid] }, S.projectPath, { button: $("btnSync"), silentOffline: true });
      } else {
        PB.toast("已定位到 " + pid + (avail.canManualSync ? "" : "（工作台离线预览）"));
      }
    });

    $("btnSync").addEventListener("click", function () {
      if (!checkHasFindings() && isCheckMcu(S.locatePart)) {
        PB.toast("当前无异常器件需要高亮（主控仅作静态标识）", "warn");
        return;
      }
      var avail = PB.getEdaSyncAvailability();
      if (!avail.canManualSync) {
        PB.toast(avail.tip, "warn");
        return;
      }
      if (S.syncing || PB.isIncompleteProject() || !S.locatePart) {
        PB.toast("先选一条带器件位号的诊断「定位」", "warn");
        return;
      }
      PB.syncToEda({ components: [S.locatePart] }, S.projectPath, { button: $("btnSync") });
    });
  }

  function openPcbLayout() {
    S.layKind = "pcb";
    $("laySeg").querySelectorAll("button").forEach(function (b) {
      b.classList.toggle("active", b.dataset.kind === S.layKind);
    });
    PB.goPage("layout");
  }

  PB.renderRepairBrief = renderRepairBrief;
  PB.renderCheckPage = renderCheckPage;
  PB.renderPinoutPreviewPanel = renderPinoutPreviewPanel;
  PB.renderPinReviewPanel = renderPinReviewPanel;
  PB.getEdaSyncAvailability = getEdaSyncAvailability;
  PB.renderCheckCanvasArea = renderCheckCanvasArea;
  PB.updateCheckLocateVisuals = updateCheckLocateVisuals;
  PB.updateSyncButton = updateSyncButton;
  PB.bindCheckEvents = bindCheckEvents;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);
