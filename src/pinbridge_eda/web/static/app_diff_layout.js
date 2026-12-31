(function (PB) {
  "use strict";
  var $ = PB.$, esc = PB.esc, S = PB.S;
  var DEFAULT_VB = PB.DEFAULT_VB, LAYOUT_CACHE = PB.LAYOUT_CACHE;

  /* =========================================================
   * 8. 页面渲染：3. 改版对比
   * ========================================================= */
  function renderDiffSelectors() {
    var list = [];
    var seen = {};
    (S.customDiffProjects || []).concat(S.examples || []).concat(S.recentProjects || []).forEach(function (item) {
      if (item.path && !seen[item.path]) {
        seen[item.path] = true;
        list.push({ label: item.name, path: item.path });
      }
    });
    if (S.projectPath && !seen[S.projectPath]) {
      list.unshift({ label: S.projectPath.split(/[\\/]/).pop(), path: S.projectPath });
    }
    var opts = list.map(function (it) {
      return '<option value="' + esc(it.path) + '">' + esc(it.label) + "</option>";
    }).join("");
    $("selV1").innerHTML = opts;
    $("selV2").innerHTML = opts;

    if (!S.v1Path && list.length) {
      var v1Cand = list.find(function (x) { return /(^|[\\/])v1([\\/]|$)/i.test(x.path); });
      var v2Cand = list.find(function (x) { return /(^|[\\/])v2([\\/]|$)/i.test(x.path); });
      S.v1Path = (v1Cand ? v1Cand.path : list[0].path);
      S.v2Path = (v2Cand ? v2Cand.path : (list[1] ? list[1].path : list[0].path));
    }
    if (S.v1Path) $("selV1").value = S.v1Path;
    if (S.v2Path) $("selV2").value = S.v2Path;
  }

  function renderDiffBuckets(counts) {
    var box = $("diffBuckets");
    var buckets = [
      ["high_risk_remaps", "高风险换脚", "bad"],
      ["lcsc_mismatches", "料号失配", "warn"],
      ["lcsc_changes", "立创 C 码变更", "ink"],
      ["footprint_changes", "封装变更", "ink"],
      ["passive_value_changes", "阻容值变更", "ink"],
      ["ignored_movements", "已忽略平移", ""]
    ];
    var visible = counts && buckets.some(function (b) { return typeof counts[b[0]] === "number"; });
    box.classList.toggle("hidden", !visible);
    box.innerHTML = visible ? buckets.map(function (b) {
      var count = counts[b[0]];
      var tone = count > 0 && b[2] ? " " + b[2] : "";
      return '<span class="chip bucket-chip' + tone + '">' + b[1] +
        "<b>" + (typeof count === "number" ? count : "—") + "</b></span>";
    }).join("") : "";
  }

  function renderDiffPage() {
    PB.renderDiffSelectors();
    var d = S.diffData;
    renderDiffBuckets(d && d.summary_counts);
    if (!d) {
      $("cmpKpis").innerHTML =
        '<div class="kpi-card"><b>—</b><span>器件新增</span></div>' +
        '<div class="kpi-card"><b>—</b><span>器件移除</span></div>' +
        '<div class="kpi-card"><b>—</b><span>参数变更</span></div>' +
        '<div class="kpi-card"><b>—</b><span>主控换脚</span></div>';
      $("chgCount").textContent = "等待对比";
      $("chgList").innerHTML = '<div class="empty"><b>选择 V1 和 V2 后点击「对比两版」</b>会自动过滤纯坐标与 ticket 噪音。</div>';
      $("diffCanvas").innerHTML = '<div class="empty" style="border:0;background:transparent"><b>待对比 · 中性占位</b><br>选择 V1 与 V2 后点击「对比两版」，此处将按图例着色并支持逐项定位。</div>';
      $("diffCanvasTip").textContent = "尚未对比，预览保持中性灰";
      $("diffBox").innerHTML = "";
      $("noiseHint").innerHTML = "";
      return;
    }

    var kpi = d.kpi_counts || {};
    $("cmpKpis").innerHTML =
      '<div class="kpi-card"><b>' + (kpi.added || 0) + "</b><span>器件新增</span></div>" +
      '<div class="kpi-card"><b>' + (kpi.removed || 0) + "</b><span>器件移除</span></div>" +
      '<div class="kpi-card"><b>' + (kpi.modified || 0) + "</b><span>参数变更</span></div>" +
      '<div class="kpi-card"><b>' + (kpi.remapped || 0) + "</b><span>主控换脚</span></div>";

    var warnsByRef = {};
    (d.warnings || []).forEach(function (w) {
      if (w && w.code === "FOOTPRINT_LCSC_MISMATCH" && w.designator) {
        (warnsByRef[w.designator] = warnsByRef[w.designator] || []).push(w);
      }
    });
    function warningHtml(ref) {
      return (warnsByRef[ref] || []).map(function (w) {
        return '<div class="chg-warn" data-warning="' + esc(w.code) + '">' +
          '<span class="chip warn">料号风险</span><span>' + esc(w.message) + "</span></div>";
      }).join("");
    }

    var items = [];
    (d.component_changes || []).forEach(function (c) {
      var ch = c.change;
      var chip = ch === "added" ? '<span class="chip ok">新增</span>'
        : (ch === "removed" ? '<span class="chip bad">移除</span>' : '<span class="chip warn">变更</span>');
      var detail = ch === "added" ? ((c.after && c.after.name) || "") + " · " + ((c.after && c.after.footprint) || "")
        : (ch === "removed" ? "原为 " + ((c.before && c.before.name) || "")
          : Object.keys(c.fields || {}).map(function (k) {
              var f = c.fields[k];
              return k + ": " + (f.before || "-") + " → " + (f.after || "-");
            }).join("，"));
      items.push({
        ref: c.designator,
        tone: ch === "added" ? "ok" : (ch === "removed" ? "bad" : "warn"),
        chip: chip,
        title: (ch === "added" ? "新增 " : (ch === "removed" ? "移除 " : "参数变更 ")) + c.designator,
        detail: detail,
        warning: warningHtml(c.designator)
      });
    });
    (d.remapped_signals || []).forEach(function (r) {
      items.push({
        ref: (d.mcu_change && d.mcu_change.after && d.mcu_change.after.designator) || "U1",
        tone: "warn",
        chip: '<span class="chip warn">换脚</span>',
        title: "信号换脚 " + r.net + "：Pin " + r.from_pin + " → Pin " + r.to_pin,
        detail: (r.from_pin_name || "") + " → " + (r.to_pin_name || "")
      });
    });

    $("chgCount").textContent = items.length + " 条";
    if (!items.length) {
      $("chgList").innerHTML = '<div class="empty"><b>没有电路语义改动</b>两版电气连接完全一致，已过滤坐标与 ticket 噪音。</div>';
    } else {
      $("chgList").innerHTML = items.map(function (it, idx) {
        var active = (S.hlPart && S.hlPart === it.ref) || S.hlAll;
        return '<div class="chg' + (active ? " active" : "") + '" data-chg="' + idx + '" data-ref="' + esc(it.ref) + '" data-tone="' + it.tone + '">' +
          '<div class="body"><div class="t" style="display:flex;align-items:center;gap:8px">' + it.chip + esc(it.title) + "</div>" +
          '<div class="d">' + esc(it.detail) + '</div>' + (it.warning || "") + '<div class="mono">ref=' + esc(it.ref) + "</div></div>" +
          '<button class="btn ghost sm" type="button">定位</button></div>';
      }).join("");
    }
    $("noiseHint").innerHTML = '<div class="noise-hint"><span>已自动忽略纯坐标移动与 ticket 递增噪音</span></div>';

    var tones = {};
    items.forEach(function (it) { if (!tones[it.ref]) tones[it.ref] = it.tone; });
    var focusPart = null;
    if (S.hlPart) {
      tones[S.hlPart] = S.hlTone || tones[S.hlPart] || "warn";
      if (!S.hlAll) focusPart = S.hlPart;
    }

    var preview = d.v2_layout_preview || { components: [], wires: [], bounds: {} };
    $("diffCanvas").innerHTML = PB.renderBoardSvg(preview, tones, d.v1_project + " → " + d.v2_project, "cvSvgDiff", focusPart, true) +
      '<button class="cv-reset hidden" id="cvDiffReset" type="button">复位视图</button>';
    var focusRect = focusPart && LAYOUT_CACHE.cvSvgDiff ? LAYOUT_CACHE.cvSvgDiff[focusPart] : null;
    PB.animateViewBox("cvSvgDiff", focusRect ? PB.focusBoxForRect(focusRect) : DEFAULT_VB, "cvDiffReset");
    $("diffCanvasTip").textContent = focusPart
      ? "已定位：" + focusPart
      : "按图例着色：绿=新增 · 红=移除 · 黄=变更/换脚";

    var patchRaw = S.diffFile === "pins" ? (d.header_patch || "") : (d.bom_patch || "");
    if (!patchRaw) {
      $("diffBox").innerHTML = '<div class="ln meta"><span class="sg"> </span><span>当前文件无差异补丁</span></div>';
    } else {
      $("diffBox").innerHTML = patchRaw.split("\n").map(function (line) {
        var cls = "ctx", sg = " ";
        if (line.indexOf("+++") === 0 || line.indexOf("---") === 0) { cls = "meta"; sg = ""; }
        else if (line.indexOf("@@") === 0) { cls = "hunk"; sg = ""; }
        else if (line.indexOf("+") === 0) { cls = "add"; sg = "+"; line = line.slice(1); }
        else if (line.indexOf("-") === 0) { cls = "del"; sg = "-"; line = line.slice(1); }
        return '<div class="ln ' + cls + '"><span class="sg">' + sg + "</span><span>" + esc(line) + "</span></div>";
      }).join("");
    }
  }

  /* =========================================================
   * 9. 页面渲染：4. 图面体检（可选，局部真实坐标 SVG + 实景槽位）
   * ========================================================= */
  function renderLocalCropSvg(region, severity) {
    if (!region || !region.bounds) return "";
    var b = region.bounds;
    var spanX = Math.max(20, b.max_x - b.min_x);
    var spanY = Math.max(20, b.max_y - b.min_y);
    var W = 420, H = 190, pad = 22;
    var scale = Math.min((W - pad * 2) / spanX, (H - pad * 2) / spanY);
    var ox = pad + (W - pad * 2 - spanX * scale) / 2;
    var oy = pad + (H - pad * 2 - spanY * scale) / 2;
    function mx(x) { return +(ox + (x - b.min_x) * scale).toFixed(1); }
    function my(y) { return +(oy + (b.max_y - y) * scale).toFixed(1); }

    var wiresHtml = (region.wires || []).map(function (w) {
      return '<line class="cv-wire" x1="' + mx(w.x1) + '" y1="' + my(w.y1) + '" x2="' + mx(w.x2) + '" y2="' + my(w.y2) + '"/>';
    }).join("");

    var compsHtml = (region.components || []).map(function (c) {
      var cx = mx(c.x), cy = my(c.y);
      return '<g><rect class="cv-part" x="' + (cx - 18) + '" y="' + (cy - 10) + '" width="36" height="20" rx="4"/>' +
        '<text class="cv-t" x="' + cx + '" y="' + (cy + 3) + '">' + esc(c.designator) + "</text></g>";
    }).join("");

    var mk = region.marker || {};
    var tx = mx(mk.x || 0), ty = my(mk.y || 0);
    var tone = severity === "bad" ? "bad" : (severity === "ok" ? "ok" : "warn");
    var markerHtml = '<rect class="crop-marker ' + tone + '" x="' + (tx - 24) + '" y="' + (ty - 16) + '" width="48" height="32" rx="6"/>' +
      '<circle class="crop-dot ' + tone + '" cx="' + tx + '" cy="' + ty + '" r="3.5"/>' +
      (mk.label ? '<text class="cv-t hl ' + tone + '" x="' + tx + '" y="' + Math.max(12, ty - 20) + '">' + esc(mk.label) + "</text>" : "");

    return '<svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="局部真实坐标视口">' +
      '<rect class="cv-board" x="4" y="4" width="' + (W - 8) + '" height="' + (H - 8) + '" rx="10"/>' +
      wiresHtml + compsHtml + markerHtml + "</svg>";
  }

  function getCurrentVisionInfo(layoutCheck) {
    var models = S.modelsState || {}, status = S.status || {};
    var review = (layoutCheck || {}).visual_review;
    var analysis = (S.analyzeData || {}).layout_check || {};
    // 删除最后一个模型后，旧的体检快照不能重新激活它。
    var sources = [models.active_vision, models.active];
    var cleared = models.ok && models.active === null && !(models.active_vision || {}).model;
    if (!cleared) {
      sources.push(status.active_vision, status.active_model, review, analysis.visual_review);
    }
    var current = sources.find(function (v) { return v && v.model; }) || {};
    var info = { model: current.model || "未配置", supports_vision: "unknown", notice_zh: "" };
    var provider = current.provider_id || current.id;
    var capability = !current.model && !cleared && review ? review.supports_vision : undefined;
    sources.forEach(function (v) {
      if (!v || !current.model || (v.model && v.model !== current.model) ||
          (provider && v.provider_id && provider !== v.provider_id)) return;
      if (!info.notice_zh) info.notice_zh = v.notice_zh;
      if (capability === undefined) capability = v.supports_vision;
    });
    if (typeof capability === "boolean") info.supports_vision = capability;
    if (!info.notice_zh && info.supports_vision === false) {
      info.notice_zh = models.non_multimodal_notice_zh || status.non_multimodal_notice_zh;
    }
    return info;
  }

  function getPcbVisionBannerState(layoutCheck) {
    if (layoutCheck && layoutCheck.has_schematics === true && Array.isArray(layoutCheck.sheets) &&
        layoutCheck.sheets.length > 0 && layoutCheck.has_pcb !== true) {
      if (layoutCheck.visual_review_executed === true) return { visible: false };
      var schInfo = PB.getCurrentVisionInfo(layoutCheck);
      var schVision = schInfo.supports_vision === true;
      var schLabel = schVision ? "当前模型支持看图" :
        (schInfo.supports_vision === false ? "当前模型不支持看图" : "未配置 / 视觉能力未知");
      return {
        visible: true, tone: schVision ? "info" : "warn", title: schLabel + " · " + schInfo.model,
        body: "本次仅完成离线原理图 SVG 渲染与坐标初筛。当前未执行 AI 实图视觉复核，可导出给多模态 AI 审图。",
        showSwitch: !schVision
      };
    }
    if (!layoutCheck || layoutCheck.has_pcb !== true || layoutCheck.pcb_skipped ||
        layoutCheck.visual_review_executed === true) return { visible: false };
    var info = PB.getCurrentVisionInfo(layoutCheck);
    var vision = info.supports_vision === true;
    var label = vision ? "当前模型支持看图（未执行 AI 实图复核）" :
      (info.supports_vision === false ? "当前模型不支持看图" : "未配置 / 视觉能力未知");
    return {
      visible: true, tone: vision ? "info" : "warn", title: label + " · " + info.model,
      body: layoutCheck.render_failed ? "PCB 图面生成失败，尚未执行 AI 实图视觉复核，请人工复核原工程。" :
      vision ?
        "当前模型支持看图，但离线体检默认仅完成 .epcb2 坐标初筛，尚未执行 AI 实图视觉复核，请人工查看下方整板与局部异常视口。" :
        "当前模型不支持看图（或视觉能力未知），本次仅完成离线 .epcb2 坐标初筛，未执行 AI 实图视觉复核，请人工核对下方局部视图或切换支持看图的模型。",
      showSwitch: !vision
    };
  }

  function renderVisionNoticeBanner(layoutCheck, node) {
    var state = getPcbVisionBannerState(layoutCheck);
    if (!state.visible) {
      if (node) {
        node.innerHTML = "";
        node.className = "pcb-vision-banner hidden";
        node.removeAttribute("data-vision-state");
        node.removeAttribute("data-visual-review-executed");
      }
      return "";
    }
    var banner = node || document.createElement("div");
    banner.className = "pcb-vision-banner " + state.tone;
    banner.setAttribute("data-vision-state", state.tone);
    banner.setAttribute("data-visual-review-executed", "false");
    banner.innerHTML = '<div><strong>' + esc(state.title) + '</strong><p>' + esc(state.body) + '</p></div>' +
      (state.showSwitch ? '<button type="button" class="btn ghost sm" data-pcb-go-model="1">去切换支持看图的模型</button>' : "");
    return banner.outerHTML;
  }

  function resetPcbView() {
    S.pcbViewMode = "overview";
    S.pcbSelectedIssueIdx = null;
    resetViewer("pcb");
    resetViewer("layPcb");
    S.schSheetIdx = 0;
    resetViewer("sch");
    S.schViewToken = null;
    PB.renderPcbLayoutPanel();
  }

  function pcbBounds(box) {
    if (!box) return "";
    return [box.x1, box.y1, box.x2, box.y2].every(Number.isFinite)
      ? "(" + box.x1 + ", " + box.y1 + ") – (" + box.x2 + ", " + box.y2 + ") mil" : "";
  }

  function pcbIssues(layout) {
    var crops = new Map((layout.crops || []).map(function (crop) { return [crop.index, crop]; }));
    return (layout.issues || []).map(function (issue, i) {
      var crop = crops.get(issue.index) || {};
      return Object.assign({}, issue, {
        index: issue.index == null ? i + 1 : issue.index,
        crop_url: issue.crop_url || crop.url,
        view_bbox: crop.view_bbox || issue.bbox
      });
    });
  }

  function pcbIssueCard(issue) {
    var active = S.pcbSelectedIssueIdx === issue.index;
    var label = issue.code === "PCB_NPTH_COPPER_INTRUSION" ? "NPTH 孔边侵铜" :
      issue.code === "PCB_COMPONENT_OVERLAP_SUSPECT" ? "器件疑似重叠" :
      (issue.code === "PCB_SILKSCREEN_ON_PAD" ? "丝印压焊盘" :
      (issue.code === "PCB_SILKSCREEN_OVERLAP" ? "丝印文字互叠" : issue.code));
    var targets = (issue.components || []).length ? issue.components : issue.targets;
    return '<button type="button" class="pcb-issue-card' + (active ? " active" : "") +
      '" data-pcb-issue-idx="' + esc(issue.index) + '" aria-pressed="' + active + '">' +
      '<strong>#' + esc(issue.index) + ' · ' + esc(label) + '</strong> ' + esc(issue.side) +
      '<span>' + esc(Array.isArray(targets) ? targets.join(" · ") : targets) + '</span>' +
      '<small>' + esc(issue.message || issue.reason) + '</small><small class="mono">' +
      pcbBounds(issue.bbox) + (issue.crop_url ? "" : " · 暂无局部图") + '</small></button>';
  }

  function pcbFailureHtml(layout) {
    var messages = [layout.error_message].concat(layout.warnings || []);
    return '<div class="empty">' + Array.from(new Set(messages.filter(Boolean))).map(esc).join("<br>") + "</div>";
  }

  function pcbDemoNotice() {
    var analysis = (S.analyzeData && S.analyzeData.analysis) || {};
    var demo = [S.projectPath, analysis.project_name, analysis.project_root].some(function (value) {
      return /(?:^|[\\/])04_pcb_layout_demo(?:[\\/]|$)/i.test(value || "");
    });
    return demo ? '<p class="sub">轻量合成演示样例（仅用于验证 2D 渲染与排版规则，非客户端原生导出）</p>' : "";
  }

  function renderPcbLayoutPanel() {
    var toggle = $("btnPcbPanelToggle"), content = $("pcbPanelContent");
    var banner = $("pcbVisionBanner"), badge = $("pcbPanelBadge");
    toggle.textContent = S.pcbPanelOpen ? "收起面板" : "展开面板";
    toggle.setAttribute("aria-expanded", String(S.pcbPanelOpen));
    $("pcbPanelBody").classList.toggle("hidden", !S.pcbPanelOpen);
    var layout = S.analyzeData && S.analyzeData.layout_check;
    var notice = pcbDemoNotice();
    var skipped = layout ? layout.has_pcb === false || layout.pcb_skipped :
      S.analyzeData && S.analyzeData.analysis && S.analyzeData.analysis.pcb_skipped;
    PB.renderVisionNoticeBanner(layout, banner);
    if (layout && layout.render_failed === true) {
      badge.className = "chip warn";
      badge.textContent = "渲染失败";
      content.innerHTML = notice + pcbFailureHtml(layout);
      return;
    }
    if (!layout || skipped || !layout.has_pcb) {
      badge.className = "chip";
      badge.textContent = skipped ? "无 PCB · 已跳过" : "待体检";
      content.innerHTML = notice + '<div class="empty">' + (skipped ?
        "当前工程未包含 .epcb2 板图，已跳过 PCB 2D 实图与排版体检。原理图体检与固件生成可正常进行。" :
        "载入工程并完成体检后，可在此查看整板与局部异常。") + '</div>';
      return;
    }
    var issues = pcbIssues(layout), counts = layout.issue_counts || {}, stats = layout.stats || {};
    var total = counts.total == null ? issues.length : counts.total;
    badge.textContent = total ? total + " 条告警" : "初筛完成";
    badge.className = "chip " + (total ? "warn" : "ok");
    var first = issues.find(function (it) { return it.crop_url; });
    var selected = issues.find(function (it) { return it.index === S.pcbSelectedIssueIdx; });
    var crop = S.pcbViewMode === "crop" && (selected || first);
    if (crop) S.pcbSelectedIssueIdx = crop.index;
    var url = crop ? crop.crop_url : layout.overview_url;
    var title = crop ? "局部异常 #" + crop.index : "整板总览";
    var summary = '器件重叠 ' + Number(counts.overlap || 0) + ' 条 · 丝印压焊盘 ' +
      Number(counts.silkscreen_on_pad || 0) + ' 条 · 丝印互叠 ' +
      Number(counts.silkscreen_overlap || 0) + ' 条';
    content.innerHTML = notice + '<div class="pcb-toolbar"><div class="seg" id="pcbViewSeg">' +
      '<button type="button" data-pcb-view="overview" class="' + (crop ? "" : "active") + '">整板总览</button>' +
      '<button type="button" data-pcb-view="crop" class="' + (crop ? "active" : "") + '"' +
      (first ? "" : " disabled") + '>局部异常视口</button></div>' +
      '<div class="pcb-zoom"><button class="btn ghost sm" type="button" id="btnPcbZoomOut" data-pcb-zoom="out" aria-label="缩小">−</button>' +
      '<span id="pcbZoomLabel" aria-live="polite"></span>' +
      '<button class="btn ghost sm" type="button" id="btnPcbZoomIn" data-pcb-zoom="in" aria-label="放大">+</button>' +
      '<button class="btn ghost sm" type="button" id="btnPcbZoomReset" data-pcb-zoom="reset">适应窗口</button>' +
      viewerActions("pcb", url) + '</div></div>' +
      '<div class="pcb-body-grid"><div class="pcb-stage"><div class="pcb-stage-scroll" data-viewer="pcb" tabindex="0">' +
      (url ? '<div class="pcb-image-wrap"><img id="pcbSvgImg" class="pcb-svg-img" src="' + esc(url) +
        '" alt="' + esc(title) + '"></div>' : "暂未生成此视图") +
      '</div><div class="pcb-caption"><b>' + esc(title) + '</b><span>焊盘 ' + esc(stats.pads) +
      ' · 器件 ' + esc(stats.components) + '</span><span class="mono">' +
      pcbBounds(crop ? crop.view_bbox : layout.board_bbox) + '</span></div></div>' +
      '<div class="pcb-issue-list" id="pcbIssueList"><b>' + summary + '</b>' +
      (total ? issues.map(pcbIssueCard).join("") :
        '<div class="pcb-pass">未发现同面器件重叠或丝印压焊盘异常</div>') + '</div></div>';
    updateViewer("pcb");
  }

  function viewerActions(kind, url) {
    if (!url) return "";
    return '<button type="button" class="btn ghost sm" data-' + kind + '-zoom="open">新窗口看大图</button>' +
      '<button type="button" class="btn ghost sm" data-viewer-full data-' + kind + '-zoom="full">全屏查看</button>';
  }

  function resetViewer(kind) {
    S[kind + "Fit"] = true;
    S[kind + "Zoom"] = 1;
  }

  function viewerNodes(kind) {
    if (kind === "layPcb") {
      const find = selector => $("layBox").querySelector(selector);
      return {img: find("[data-lay-pcb-img]"), label: find("[data-lay-pcb-label]"),
        out: find('[data-lay-pcb-zoom="out"]'), zoomIn: find('[data-lay-pcb-zoom="in"]'),
        reset: find('[data-lay-pcb-zoom="reset"]')};
    }
    const prefix = kind === "sch" ? "btnSchZoom" : "btnPcbZoom";
    return {img: $(kind + "SvgImg"), label: $(kind + "ZoomLabel"),
      out: $(prefix + "Out"), zoomIn: $(prefix + "In"), reset: $(prefix + "Reset")};
  }

  function updateViewer(kind) {
    const {img, label, out, zoomIn, reset} = viewerNodes(kind);
    const zoom = S[kind + "Zoom"], fit = S[kind + "Fit"];
    const width = Math.round(zoom * 100) + "%";
    if (img && img.parentNode) {
      img.parentNode.classList.toggle("is-fit", fit);
      img.parentNode.style.width = width;
    }
    if (label) label.textContent = fit ? "适应" : width;
    if (out) out.disabled = !img || zoom <= 0.2;
    if (zoomIn) zoomIn.disabled = !img || zoom >= 3;
    if (reset) reset.disabled = !img;
  }

  function viewerAction(kind, action) {
    const img = viewerNodes(kind).img;
    if (!img) return;
    if (action === "open" || action === "full") {
      const openImage = () => window.open(img.src, "_blank", "noopener");
      const panel = img.closest("#pcbPanelContent, #schPreviewPanel, .pcb-preview");
      if (action === "open" || !panel.requestFullscreen || document.fullscreenEnabled === false) return openImage();
      if (document.fullscreenElement === panel) return document.exitFullscreen();
      try { Promise.resolve(panel.requestFullscreen()).catch(openImage); } catch { openImage(); }
      return;
    }
    if (action === "reset") {
      resetViewer(kind);
      img.closest(".pcb-stage-scroll").scrollTo(0, 0);
    } else {
      const percent = Math.round(S[kind + "Zoom"] * 100);
      const next = action === "in" ? (percent === 20 ? 25 : percent + 25) : percent - 25;
      S[kind + "Zoom"] = Math.max(20, Math.min(300, next)) / 100;
      S[kind + "Fit"] = false;
    }
    updateViewer(kind);
  }

  function bindViewerGestures(root) {
    let drag = null;
    root.addEventListener("wheel", function (e) {
      const stage = e.target.closest("[data-viewer]");
      if (!stage || !e.ctrlKey || !e.deltaY) return;
      e.preventDefault();
      viewerAction(stage.dataset.viewer, e.deltaY < 0 ? "in" : "out");
    }, {passive: false});
    root.addEventListener("pointerdown", function (e) {
      const stage = e.target.closest("[data-viewer]");
      if (!stage || e.button !== 0 || e.pointerType === "touch" || S[stage.dataset.viewer + "Fit"]) return;
      if (stage.scrollWidth <= stage.clientWidth && stage.scrollHeight <= stage.clientHeight) return;
      e.preventDefault();
      stage.setPointerCapture(e.pointerId);
      drag = {stage, id: e.pointerId, x: e.clientX + stage.scrollLeft, y: e.clientY + stage.scrollTop};
      stage.classList.add("is-dragging");
    });
    root.addEventListener("pointermove", function (e) {
      if (drag && drag.id === e.pointerId) drag.stage.scrollTo(drag.x - e.clientX, drag.y - e.clientY);
    });
    function endDrag(e) {
      if (!drag || drag.id !== e.pointerId) return;
      drag.stage.classList.remove("is-dragging");
      drag = null;
    }
    ["pointerup", "pointercancel", "lostpointercapture"].forEach(type => root.addEventListener(type, endDrag));
  }

  function handlePcbAction(e) {
    var button = e.target.closest("button");
    if (!button) return;
    var idx = button.getAttribute("data-pcb-issue-idx");
    var view = button.getAttribute("data-pcb-view");
    if (idx === null && !view) {
      if (button.dataset.pcbZoom) viewerAction("pcb", button.dataset.pcbZoom);
      return;
    }
    var scroll = $("pcbIssueList").scrollTop;
    if (idx !== null) {
      view = S.pcbSelectedIssueIdx === Number(idx) ? "overview" : "crop";
      S.pcbSelectedIssueIdx = Number(idx);
    }
    if (view === "overview" || idx === null) S.pcbSelectedIssueIdx = null;
    S.pcbViewMode = view;
    resetViewer("pcb");
    PB.renderPcbLayoutPanel();
    $("pcbIssueList").scrollTop = scroll;
    var selector = idx !== null ? '[data-pcb-issue-idx="' + Number(idx) + '"]' : '[data-pcb-view="' + view + '"]';
    $("pcbPanelContent").querySelector(selector).focus({ preventScroll: true });
  }

  function schSheetTitle(sheet, idx) {
    return "P" + esc(sheet.page_number || idx + 1) + " · " + esc(sheet.title || "原理图");
  }

  function schPreviewHtml(sheets) {
    var sheet = sheets[S.schSheetIdx], stats = sheet.stats || {};
    var title = schSheetTitle(sheet, S.schSheetIdx);
    var parts = "器件 " + esc(stats.components || 0);
    var lines = "导线 " + esc(stats.wires || 0) + " · 端口 " + esc(stats.ports || 0);
    var bar, position = "";
    if (sheets.length === 1) {
      bar = '<div class="sch-sheet-single"><b>' + title + '</b><span>' + parts + ' · ' + lines + '</span></div>';
    } else {
      bar = '<div class="seg sch-sheet-seg" role="group" aria-label="切换原理图页">' + sheets.map(function (page, i) {
        var active = i === S.schSheetIdx;
        return '<button type="button" class="sch-sheet-btn' + (active ? " active" : "") +
          '" data-sch-sheet="' + i + '" aria-pressed="' + active + '"><span>' + schSheetTitle(page, i) + '</span>' +
          (page.issue_count > 0 ? '<span class="sch-sheet-pill" aria-label="' + esc(page.issue_count) +
            ' 条告警">' + esc(page.issue_count) + '</span>' : "") + '</button>';
      }).join("") + '</div>';
      position = '<span>第 ' + (S.schSheetIdx + 1) + '/' + sheets.length + ' 页</span>';
    }
    var issues = sheet.issue_count > 0 ? '<span class="chip warn">' + esc(sheet.issue_count) + ' 条告警</span>' :
      '<span class="chip ok">本页无图面告警</span>';
    return '<section class="card sch-preview-panel" id="schPreviewPanel" data-role="sch-preview-panel" aria-label="原理图预览">' +
      '<div class="pcb-toolbar sch-toolbar"><div id="schSheetBar" class="sch-sheet-bar">' + bar + '</div>' +
      '<div class="pcb-zoom"><button class="btn ghost sm" type="button" id="btnSchZoomOut" data-sch-zoom="out" aria-label="缩小">−</button>' +
      '<span id="schZoomLabel" class="sch-zoom-label" aria-live="polite"></span>' +
      '<button class="btn ghost sm" type="button" id="btnSchZoomIn" data-sch-zoom="in" aria-label="放大">+</button>' +
      '<button class="btn ghost sm" type="button" id="btnSchZoomReset" data-sch-zoom="reset">适应窗口</button>' +
      viewerActions("sch", sheet.overview_url) + '</div></div>' +
      '<div class="pcb-stage sch-stage"><div class="pcb-stage-scroll sch-stage-scroll" data-viewer="sch" tabindex="0">' +
      (sheet.overview_url ? '<div class="pcb-image-wrap sch-image-wrap"><img id="schSvgImg" class="pcb-svg-img sch-svg-img" src="' +
        esc(sheet.overview_url) + '" alt="' + title + ' 原理图总览"></div>' : "本页暂无总览图") +
      '</div><div class="pcb-caption sch-caption"><b>' + title + '</b><span>' + parts + ' · 引脚 ' +
      esc(stats.pins || 0) + ' · ' + lines + '</span>' + issues + position + '</div></div></section>';
  }

  function updateSchZoom() {
    updateViewer("sch");
  }

  function cropSlotHtml(it) {
    var hasImg = !!it.crop_image_url;
    var hasSvg = !!it.crop_svg;
    var hasRegion = !!it.crop_region;
    var stageBody = "";
    var badgeText = "局部坐标视口";
    if (hasImg) {
      var schCrop = it.crop_image_url.startsWith("/api/sch-svg/");
      badgeText = schCrop ? "原理图局部裁剪" : "实景截图";
      stageBody = '<img src="' + esc(it.crop_image_url) + '" alt="' + esc(it.name) + ' ' +
        (schCrop ? badgeText : "局部实景裁切") + '">';
    } else if (hasSvg) {
      stageBody = it.crop_svg;
    } else if (hasRegion) {
      stageBody = renderLocalCropSvg(it.crop_region, it.severity);
    } else {
      stageBody = '<div class="crop-placeholder">暂无可绘制的局部坐标记录（坐标 ' + esc(it.crop_coord || "—") + "）。</div>";
      badgeText = "无坐标数据";
    }
    return '<div class="crop">' +
      '<div class="crop-head"><span>' + esc(it.crop_layer || "图面") + '</span>' +
      '<span class="crop-badge' + (hasImg ? " real" : "") + '">' + badgeText + "</span></div>" +
      '<div class="crop-stage">' + stageBody + "</div>" +
      '<div class="crop-info"><span class="mono">坐标 · ' + esc(it.crop_coord || "—") + "</span>" +
      '<button class="btn quiet sm" data-croplocate="' + esc(it.target_ref || "") + '" data-croptype="' + esc(it.target_type || "component") + '" type="button">在嘉立创定位</button></div></div>';
  }

  function renderLayoutPage() {
    var box = $("layBox");
    var preview = pcbDemoNotice();
    if (!S.layOn) {
      box.innerHTML = preview + '<div class="empty"><b>图面体检已停用</b>主流程不受影响，体检、代码生成与校验均可正常运行。</div>';
      return;
    }
    if (!S.layData) {
      box.innerHTML = preview + '<div class="empty"><b>正在准备图面体检数据…</b></div>';
      return;
    }
    var layout = S.layData.layout_check || {};
    if (S.layKind === "pcb" && layout.render_failed === true) {
      box.innerHTML = preview + PB.renderVisionNoticeBanner(layout) + '<span class="chip warn">渲染失败</span>' + pcbFailureHtml(layout);
      return;
    }
    if (S.layKind === "pcb" && (S.layData.pcb_skipped || S.layData.has_pcb === false || layout.pcb_skipped || layout.has_pcb === false)) {
      box.innerHTML = preview + '<div class="empty"><b>当前工程未含 PCB 板图（已跳过 PCB 检查）</b>' +
        esc(S.layData.message || "仅包含原理图时，主流程完全正常，无需阻断。") + "</div>";
      return;
    }
    if (S.layKind === "pcb") {
      preview += PB.renderVisionNoticeBanner(S.layData.layout_check);
      if (layout.overview_url) {
        preview += '<section class="card pcb-preview" data-lay-pcb-panel><div class="pcb-toolbar"><b>整板总览</b>' +
          '<div class="pcb-zoom"><button type="button" class="btn ghost sm" data-lay-pcb-zoom="out" aria-label="缩小">−</button>' +
          '<span data-lay-pcb-label aria-live="polite"></span>' +
          '<button type="button" class="btn ghost sm" data-lay-pcb-zoom="in" aria-label="放大">+</button>' +
          '<button type="button" class="btn ghost sm" data-lay-pcb-zoom="reset">适应窗口</button>' +
          viewerActions("lay-pcb", layout.overview_url) + '</div></div>' +
          '<div class="pcb-stage"><div class="pcb-stage-scroll" data-viewer="layPcb" tabindex="0">' +
          '<div class="pcb-image-wrap"><img data-lay-pcb-img class="pcb-svg-img" src="' +
          esc(layout.overview_url) + '" alt="PCB 整板总览"></div></div></div></section>';
      }
    }
    var schView = S.layKind === "sch" && S.layData.sch_view;
    var sheets = schView && schView.ok !== false && Array.isArray(schView.sheets) ? schView.sheets : [];
    if (schView && schView.session_token !== S.schViewToken) {
      S.schViewToken = schView.session_token;
      S.schSheetIdx = 0;
      resetViewer("sch");
    }
    if (sheets.length) {
      S.schSheetIdx = Math.max(0, Math.min(sheets.length - 1, S.schSheetIdx));
      preview += PB.renderVisionNoticeBanner(schView) + schPreviewHtml(sheets);
    } else if (schView && schView.ok === false) {
      preview += '<div class="bound sch-render-warning" role="status">' +
        ((schView.warnings || []).map(esc).join("<br>") || "原理图渲染失败，仍可查看坐标初筛结果。") + '</div>';
    }
    var items = S.layData.items || [];
    var cards = items.map(function (it, i) {
      var chip = it.severity === "bad" ? '<span class="chip bad">阻断</span>'
        : (it.severity === "warn" ? '<span class="chip warn">建议</span>' : '<span class="chip ok">通过</span>');
      var open = !!S.layOpen[it.id];
      return '<div class="lay"><div class="lay-head"><span class="idx">0' + (i + 1) + "</span><h3>" + esc(it.name) + "</h3>" +
        '<span class="right">' + chip + '<span class="tag">命中 ' + (it.hits || 0) + "</span>" +
        '<button class="btn quiet sm" data-shot="' + esc(it.id) + '" type="button">' + (open ? "收起视口" : "看局部视口") + "</button></span></div>" +
        "<p><b>判定：</b>" + esc(it.rule) + "</p>" +
        "<p><b>现象：</b>" + esc(it.what) + "</p>" +
        "<p><b>建议：</b>" + esc(it.fix) + "</p>" +
        (open ? cropSlotHtml(it) : "") + "</div>";
    }).join("");
    box.innerHTML = preview + (cards ? '<div class="lay-grid">' + cards + '</div>' :
      '<div class="empty"><b>暂无扫描项</b>' + esc(S.layData.message || "") + "</div>");
    if (sheets.length) updateSchZoom();
    if (S.layKind === "pcb" && layout.overview_url) updateViewer("layPcb");
  }

  function bindDiffLayoutEvents() {
    $("btnPcbPanelToggle").addEventListener("click", function () {
      S.pcbPanelOpen = !S.pcbPanelOpen;
      PB.renderPcbLayoutPanel();
    });
    $("pcbPanelContent").addEventListener("click", handlePcbAction);
    bindViewerGestures($("pcbPanelContent"));
    bindViewerGestures($("layBox"));
    document.addEventListener("fullscreenchange", function () {
      document.querySelectorAll("[data-viewer-full]").forEach(function (btn) {
        btn.textContent = document.fullscreenElement && document.fullscreenElement.contains(btn) ? "退出全屏" : "全屏查看";
      });
    });
    document.addEventListener("click", function (e) {
      if (e.target.closest("[data-pcb-go-model]")) PB.goPage("model");
    });

    // 改版对比
    $("selV1").addEventListener("change", function () {
      S.v1Path = this.value;
      S.diffData = null;
      S.hlPart = null; S.hlAll = false; S.hlTone = "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      PB.renderDiffPage();
    });
    $("selV2").addEventListener("change", function () {
      S.v2Path = this.value;
      S.diffData = null;
      S.hlPart = null; S.hlAll = false; S.hlTone = "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      PB.renderDiffPage();
    });
    $("btnRunDiff").addEventListener("click", function () { return PB.runDiffNow(); });
    $("btnCopyDiff").addEventListener("click", function () {
      if (!S.diffData) { PB.toast("请先对比两版工程", "warn"); return; }
      var raw = S.diffFile === "pins" ? (S.diffData.header_patch || "") : (S.diffData.bom_patch || "");
      if (!raw) { PB.toast("当前补丁为空，无需复制", "warn"); return; }
      PB.copyText(raw, "已复制 " + (S.diffFile === "pins" ? "board_pins.patch" : "bom.patch"));
    });
    $("btnDlDiff").addEventListener("click", function () {
      if (!S.diffData) { PB.toast("请先对比两版工程", "warn"); return; }
      var raw = S.diffFile === "pins" ? (S.diffData.header_patch || "") : (S.diffData.bom_patch || "");
      if (!raw) { PB.toast("当前补丁为空，无需下载", "warn"); return; }
      PB.downloadText(S.diffFile === "pins" ? "board_pins.patch" : "bom.patch", raw);
    });
    $("btnHlAll").addEventListener("click", function () {
      S.hlAll = !S.hlAll; S.hlPart = null;
      this.textContent = S.hlAll ? "取消高亮" : "画布高亮改动";
      PB.renderDiffPage();
    });
    $("chgList").addEventListener("click", function (e) {
      var row = e.target.closest("[data-chg]");
      if (!row) return;
      S.hlAll = false;
      S.hlPart = row.getAttribute("data-ref");
      S.hlTone = row.getAttribute("data-tone") || "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      PB.renderDiffPage();
      var eda = S.status && S.status.eda;
      if (!S.syncing && eda && eda.cli_found && S.v2Path && S.hlPart) {
        PB.syncToEda({ components: [S.hlPart] }, S.v2Path, { silentOffline: true });
      }
    });
    $("diffCanvas").addEventListener("click", function (e) {
      if (e.target.closest("#cvDiffReset")) PB.animateViewBox("cvSvgDiff", DEFAULT_VB, "cvDiffReset");
    });
    $("diffSeg").addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      S.diffFile = b.getAttribute("data-file");
      Array.prototype.forEach.call(this.querySelectorAll("button"), function (x) {
        x.classList.toggle("active", x.getAttribute("data-file") === S.diffFile);
      });
      PB.renderDiffPage();
    });

    // 图面体检
    $("laySeg").addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      S.layKind = b.getAttribute("data-kind");
      Array.prototype.forEach.call(this.querySelectorAll("button"), function (x) {
        x.classList.toggle("active", x.getAttribute("data-kind") === S.layKind);
      });
      PB.refreshLayoutCheck();
    });
    $("laySwitch").addEventListener("click", function () {
      S.layOn = !S.layOn;
      this.classList.toggle("on", S.layOn);
      if (S.layOn) PB.refreshLayoutCheck();
      else PB.renderLayoutPage();
    });
    var layBox = $("layBox");
    layBox.addEventListener("click", function (e) {
      var sheet = e.target.closest("[data-sch-sheet]");
      if (sheet) {
        S.schSheetIdx = Number(sheet.getAttribute("data-sch-sheet"));
        resetViewer("sch");
        PB.renderLayoutPage();
        var current = layBox.querySelector && layBox.querySelector('[data-sch-sheet="' + S.schSheetIdx + '"]');
        if (current && current.focus) current.focus({ preventScroll: true });
        return;
      }
      var zoom = e.target.closest("[data-sch-zoom]");
      if (zoom) {
        return viewerAction("sch", zoom.getAttribute("data-sch-zoom"));
      }
      var pcbZoom = e.target.closest("[data-lay-pcb-zoom]");
      if (pcbZoom) return viewerAction("layPcb", pcbZoom.getAttribute("data-lay-pcb-zoom"));
      var shot = e.target.closest("[data-shot]");
      if (shot) {
        var id = shot.getAttribute("data-shot");
        S.layOpen[id] = !S.layOpen[id];
        PB.renderLayoutPage();
        return;
      }
      var loc = e.target.closest("[data-croplocate]");
      if (loc) {
        var ref = loc.getAttribute("data-croplocate");
        var kind = loc.getAttribute("data-croptype") || "component";
        if (!ref) { PB.toast("该项暂无特定位号，已记录视口位置"); return; }
        var targets = (kind === "net") ? { nets: [ref] } : { components: [ref] };
        PB.syncToEda(targets, S.projectPath, {});
      }
    });
  }

  PB.renderDiffSelectors = renderDiffSelectors;
  PB.renderDiffPage = renderDiffPage;
  PB.getCurrentVisionInfo = getCurrentVisionInfo;
  PB.getPcbVisionBannerState = getPcbVisionBannerState;
  PB.renderVisionNoticeBanner = renderVisionNoticeBanner;
  PB.resetPcbView = resetPcbView;
  PB.renderPcbLayoutPanel = renderPcbLayoutPanel;
  PB.renderLayoutPage = renderLayoutPage;
  PB.bindDiffLayoutEvents = bindDiffLayoutEvents;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);
