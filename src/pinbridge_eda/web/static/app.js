(function () {
  "use strict";

  /* =========================================================
   * 1. API 请求层（纯标准 fetch，零 Mock 假数据）
   * ========================================================= */
  var Api = {
    request: function (url, method, body) {
      var opts = {
        method: method || "GET",
        headers: { "Accept": "application/json" }
      };
      if (body !== undefined) {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
      }
      return fetch(url, opts).then(function (resp) {
        return resp.text().then(function (txt) {
          var data = {};
          try { data = txt ? JSON.parse(txt) : {}; } catch (e) { data = { ok: false, error: txt || "响应解析失败" }; }
          if (!resp.ok && !data.blocked_by_mismatch) {
            var err = new Error(data.error || ("HTTP " + resp.status));
            err.payload = data;
            err.status = resp.status;
            throw err;
          }
          return data;
        });
      });
    },
    getStatus: function () { return Api.request("/api/status", "GET"); },
    getModels: function () { return Api.request("/api/models", "GET"); },
    pickProject: function (mode) { return Api.request("/api/pick-project", "POST", { mode: mode || "dir" }); },
    analyze: function (projectPath, mcu, live, sessionId) {
      return Api.request("/api/analyze", "POST", {
        project_path: projectPath,
        mcu_designator: mcu || null,
        live: !!live,
        session_id: sessionId || null
      });
    },
    generate: function (projectPath, mcu, allowWarnings, useLlm) {
      return Api.request("/api/generate", "POST", {
        project_path: projectPath,
        mcu_designator: mcu || null,
        allow_warnings: !!allowWarnings,
        use_llm: !!useLlm
      });
    },
    diff: function (v1Path, v2Path, highlight, sessionId) {
      return Api.request("/api/diff", "POST", {
        v1_path: v1Path,
        v2_path: v2Path,
        highlight: !!highlight,
        session_id: sessionId || null
      });
    },
    highlight: function (targets, sessionId, projectPath) {
      return Api.request("/api/highlight", "POST", {
        components: targets.components || null,
        pins: targets.pins || null,
        nets: targets.nets || null,
        session_id: sessionId || null,
        project_path: projectPath || null
      });
    },
    layoutCheck: function (projectPath, kind) {
      return Api.request("/api/layout-check", "POST", {
        project_path: projectPath,
        kind: kind || "sch"
      });
    },
    advancedFeature: function (projectPath, featureId, mcu) {
      return Api.request("/api/advanced-feature", "POST", {
        project_path: projectPath,
        feature_id: featureId,
        mcu_designator: mcu || null
      });
    },
    mutateModels: function (payload) {
      return Api.request("/api/models", "POST", payload);
    },
    openAppDir: function () {
      return Api.request("/api/open-app-dir", "POST", {});
    }
  };

  /* =========================================================
   * 2. 全局状态（仅维护真实接口返回与界面视图态）
   * ========================================================= */
  var S = {
    theme: "light",
    page: "check",
    status: null,
    examples: [],
    recentProjects: [],
    projectPath: "",
    mcuOverride: null,
    mcuEdit: false,
    analyzeData: null,
    generateData: null,
    locatePart: null,
    locateId: null,
    lastCheck: "--:--:--",
    running: false,
    ranOnce: false,
    syncing: false,
    file: "pins",
    traceMode: "timeline",
    advPanelOpen: false,
    advRunning: false,
    advCache: {},
    compilerHintDismissed: false,
    v1Path: "",
    v2Path: "",
    diffData: null,
    diffFile: "pins",
    hlPart: null,
    hlTone: null,
    hlAll: false,
    layKind: "sch",
    layOn: true,
    layData: null,
    layOpen: {},
    llmRunning: false,
    picking: false,
    pickTarget: "main",
    customDiffProjects: [],
    lastStatusPoll: 0,
    modelsState: { active: null, configured: [], presets: [], subscription_endpoints: {} },
    form: "preset",
    editing: null,
    advOpen: false,
    formModels: []
  };

  var DEFAULT_VB = [0, 0, 560, 220];
  var VB_STATE = { cvSvg: DEFAULT_VB.slice(), cvSvgDiff: DEFAULT_VB.slice() };
  var VB_RAF = {};
  var LAYOUT_CACHE = { cvSvg: null, cvSvgDiff: null };

  /* =========================================================
   * 3. 通用 DOM 与格式化工具
   * ========================================================= */
  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s === undefined || s === null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function nowStr() { return new Date().toTimeString().slice(0, 8); }
  function reduceMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function toast(msg, kind) {
    var box = $("toasts");
    while (box.children.length >= 3) box.removeChild(box.firstChild);
    var t = document.createElement("div");
    t.className = "toast";
    var d = kind === "bad" ? "dot bad" : (kind === "warn" ? "dot warn" : "dot");
    t.innerHTML = '<span class="' + d + '"></span><span>' + esc(msg) + "</span>";
    box.appendChild(t);
    setTimeout(function () { t.classList.add("out"); }, 2800);
    setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, 3100);
  }

  function copyText(text, okMsg, onOk) {
    function done() {
      toast(okMsg);
      if (onOk) onOk();
    }
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); done(); }
      catch (e) { toast("浏览器拦截了剪贴板访问，请手动复制", "warn"); }
      document.body.removeChild(ta);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, fallback);
    } else {
      fallback();
    }
  }

  function downloadText(name, text) {
    var blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url; a.download = name;
    document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(url); if (a.parentNode) a.parentNode.removeChild(a); }, 300);
    toast("已开始下载 " + name);
  }

  /* =========================================================
   * 4. 主题与顶部状态栏渲染
   * ========================================================= */
  function applyTheme(t, flash) {
    S.theme = t === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", S.theme);
    var btn = $("themeBtn");
    btn.setAttribute("aria-pressed", S.theme === "dark" ? "true" : "false");
    $("themeLabel").textContent = S.theme === "dark" ? "浅色模式" : "深色模式";
    $("themeNow").textContent = S.theme === "dark" ? "当前 深色" : "当前 浅色";
    try { localStorage.setItem("pb-theme", S.theme); } catch (e) {}
    if (flash) {
      btn.classList.add("flash");
      setTimeout(function () { btn.classList.remove("flash"); }, 320);
    }
  }

  function isIncompleteProject() {
    var h = (S.analyzeData && S.analyzeData.analysis && S.analyzeData.analysis.project_health) || {};
    return !!(h.is_orphan_index || (S.analyzeData && !h.has_schematics));
  }

  function renderTop() {
    var ana = S.analyzeData && S.analyzeData.analysis;
    var incomplete = isIncompleteProject();
    var projName = ana ? (ana.project_name || "未命名工程") : (S.projectPath ? S.projectPath.split(/[\\/]/).pop() : "选择工程");
    $("topName").textContent = projName;

    var meta = "请选择工程";
    if (incomplete) meta = "缺少原理图文件";
    else if (ana) {
      var mcuName = (ana.mcu && ana.mcu.name) ? ana.mcu.name : "未识别主控";
      meta = mcuName + " · " + ana.component_count + " 器件";
    }
    $("topMeta").textContent = meta;
    $("topNote").textContent = "上次体检 " + S.lastCheck;
    $("top").classList.toggle("hidden", S.page === "model");

    // 嘉立创连接状态（短文本防挤屏，完整说明写入悬停 title）
    var eda = (S.status && S.status.eda) || {};
    var dot = $("edaDot");
    var txt = $("edaStatusText");
    var chipEl = $("edaChip");
    var shortVer = (eda.version || "").replace(/^(\d+\.\d+\.\d+)\..+$/, "$1");
    if (eda.connected) {
      dot.className = "dot";
      txt.textContent = "嘉立创 " + (shortVer ? shortVer + " · " : "") + "已连接";
      chipEl.title = (eda.message || "已连接嘉立创工程") + " · 点击重新检测";
    } else if (eda.home_only) {
      dot.className = "dot warn";
      txt.textContent = "嘉立创 " + (shortVer ? shortVer + " · " : "") + "主页面";
      chipEl.title = "仅停留在嘉立创主页面：点「定位」会自动打开真实工程 · 点击重新检测";
    } else if (eda.cli_found) {
      dot.className = "dot warn";
      txt.textContent = "嘉立创未启动 · 离线可用";
      chipEl.title = "已安装客户端但未启动：点真实工程「定位」可自动拉起 · 点击重新检测";
    } else {
      dot.className = "dot gray";
      txt.textContent = "未检测到客户端 · 离线可用";
      chipEl.title = "未在本机检测到嘉立创专业版/国际版 CLI（本地体检与代码生成照常可用）· 点击重新检测";
    }

    // 当前生效模型轻展示位
    var act = S.modelsState && S.modelsState.active;
    var chip = $("modelChip");
    var lbl = $("modelChipName");
    if (act && act.model) {
      chip.classList.remove("warn");
      lbl.textContent = act.model;
      chip.title = "当前生效模型：" + act.model + " · 点击前往设置";
    } else {
      chip.classList.add("warn");
      lbl.textContent = "未配置模型";
      chip.title = "未配置大模型密钥（本地纯确定性体检依然可用）· 点击前往设置";
    }

    var runBtn = $("btnRun");
    runBtn.classList.toggle("is-off", incomplete || !S.projectPath);
    if (!S.running) {
      runBtn.disabled = incomplete || !S.projectPath;
      runBtn.innerHTML = S.ranOnce && !incomplete ? "✓ 一键体检" : "一键体检";
    }
  }

  function renderProjectMenu() {
    var html = "";
    var recentList = (S.recentProjects || []).slice(0, 2);
    if (recentList.length) {
      html += '<div class="menu-cap">最近本地工程（仅本机缓存）</div>';
      recentList.forEach(function (rp) {
        var cur = S.projectPath && rp.path === S.projectPath;
        html += '<button class="menu-item" data-pick-path="' + esc(rp.path) + '" type="button"><span>' +
          '<span class="t">' + esc(rp.name) + "</span>" +
          '<span class="s">' + esc(rp.mcu || "已缓存") + " · " + (rp.components || 0) + " 器件 / " + (rp.nets || 0) + " 网络</span>" +
          "</span>" + (cur ? '<span class="cur">当前</span>' : "") + "</button>";
      });
      html += '<div class="menu-sep"></div>';
    }

    html += '<div class="menu-cap">公开测试样例（examples/）</div>';
    (S.examples || []).filter(function (ex) { return !ex.diff_only; }).forEach(function (ex) {
      var cur = S.projectPath && ex.path === S.projectPath;
      html += '<button class="menu-item" data-pick-path="' + esc(ex.path) + '" type="button"><span>' +
        '<span class="t">' + esc(ex.name) + "</span>" +
        '<span class="s">' + esc(ex.desc) + "</span>" +
        "</span>" + (cur ? '<span class="cur">当前</span>' : "") + "</button>";
    });

    html += '<div class="menu-sep"></div>';
    html += '<button class="menu-item" data-pick-path="__open__" type="button"><span>' +
      '<span class="t">打开本地工程文件夹 / .eprj3…</span>' +
      '<span class="s">本机只读解析，绝不扫描个人工程目录</span>' +
      "</span></button>";

    $("projMenu").innerHTML = html;
  }

  /* =========================================================
   * 5. 真实坐标交互式 SVG 画布与动画引擎
   * ========================================================= */
  function buildBoardGeometry(preview, tones) {
    tones = tones || {};
    var comps = (preview && preview.components) || [];
    var wires = (preview && preview.wires) || [];
    var bounds = (preview && preview.bounds) || { min_x: 0, max_x: 100, min_y: 0, max_y: 100 };

    var minX = bounds.min_x, maxX = bounds.max_x;
    var minY = bounds.min_y, maxY = bounds.max_y;
    var spanX = Math.max(20, maxX - minX);
    var spanY = Math.max(20, maxY - minY);

    var padL = 42, padR = 42, padT = 30, padB = 34;
    var drawW = 560 - padL - padR;
    var drawH = 220 - padT - padB;
    var scale = Math.min(drawW / spanX, drawH / spanY);
    var offX = padL + (drawW - spanX * scale) / 2;
    var offY = padT + (drawH - spanY * scale) / 2;

    function mapX(x) { return +(offX + (x - minX) * scale).toFixed(1); }
    function mapY(y) { return +(offY + (maxY - y) * scale).toFixed(1); }

    var boxes = {};
    var compNodes = [];
    comps.forEach(function (c) {
      var des = c.designator;
      if (!des) return;
      var cx = mapX(c.x);
      var cy = mapY(c.y);
      var w = c.is_mcu ? 72 : 34;
      var h = c.is_mcu ? 44 : 20;
      var x = Math.max(18, Math.min(542 - w, +(cx - w / 2).toFixed(1)));
      var y = Math.max(18, Math.min(198 - h, +(cy - h / 2).toFixed(1)));
      boxes[des] = { x: x, y: y, w: w, h: h };
      compNodes.push({ c: c, x: x, y: y, w: w, h: h });
    });

    var wireLines = wires.slice(0, 260).map(function (w) {
      return {
        x1: mapX(w.x1), y1: mapY(w.y1),
        x2: mapX(w.x2), y2: mapY(w.y2)
      };
    });

    return { boxes: boxes, compNodes: compNodes, wireLines: wireLines };
  }

  function focusBoxForRect(b) {
    if (!b) return DEFAULT_VB.slice();
    var pad = 42;
    var w = b.w + pad * 2;
    var h = b.h + pad * 2;
    var ratio = 560 / 220;
    if (w / h > ratio) h = w / ratio;
    else w = h * ratio;
    var minW = Math.round(560 / 1.85);
    if (w < minW) { w = minW; h = w / ratio; }
    var cx = b.x + b.w / 2, cy = b.y + b.h / 2;
    var x = Math.max(0, Math.min(560 - w, cx - w / 2));
    var y = Math.max(0, Math.min(220 - h, cy - h / 2));
    return [x, y, w, h];
  }

  function animateViewBox(svgId, targetBox, resetBtnId) {
    var svg = $(svgId);
    if (!svg) return;
    if (VB_RAF[svgId]) { cancelAnimationFrame(VB_RAF[svgId]); VB_RAF[svgId] = null; }
    var from = (VB_STATE[svgId] || DEFAULT_VB).slice();
    var to = targetBox.slice();
    var isZoomed = Math.abs(to[2] - DEFAULT_VB[2]) > 4;
    var rbtn = resetBtnId ? $(resetBtnId) : null;
    if (rbtn) rbtn.classList.toggle("hidden", !isZoomed);

    if (reduceMotion()) {
      VB_STATE[svgId] = to;
      svg.setAttribute("viewBox", to.map(function (n) { return n.toFixed(1); }).join(" "));
      return;
    }
    var start = performance.now(), dur = 420;
    function step(now) {
      var t = Math.min(1, (now - start) / dur);
      var k = 1 - Math.pow(1 - t, 3);
      var cur = [
        from[0] + (to[0] - from[0]) * k,
        from[1] + (to[1] - from[1]) * k,
        from[2] + (to[2] - from[2]) * k,
        from[3] + (to[3] - from[3]) * k
      ];
      VB_STATE[svgId] = cur;
      svg.setAttribute("viewBox", cur.map(function (n) { return n.toFixed(2); }).join(" "));
      if (t < 1) VB_RAF[svgId] = requestAnimationFrame(step);
      else VB_RAF[svgId] = null;
    }
    VB_RAF[svgId] = requestAnimationFrame(step);
  }

  function renderBoardSvg(preview, tones, caption, svgId, focusPart) {
    var geom = buildBoardGeometry(preview, tones);
    LAYOUT_CACHE[svgId] = geom.boxes;
    var curVb = (VB_STATE[svgId] || DEFAULT_VB).map(function (n) { return n.toFixed(2); }).join(" ");

    var wiresHtml = geom.wireLines.map(function (w) {
      return '<line class="cv-wire" x1="' + w.x1 + '" y1="' + w.y1 + '" x2="' + w.x2 + '" y2="' + w.y2 + '"/>';
    }).join("");

    var partsHtml = geom.compNodes.map(function (item) {
      var c = item.c;
      var t = tones[c.designator];
      if (!t && c.is_mcu) t = "ok";
      var pCls = "cv-part" + (t ? " hl " + t : "");
      var tCls = "cv-t" + (t ? " hl " + t : "");
      return '<g class="cv-node" data-part="' + esc(c.designator) + '">' +
        '<rect class="' + pCls + '" x="' + item.x + '" y="' + item.y + '" width="' + item.w + '" height="' + item.h + '" rx="5"/>' +
        '<text class="' + tCls + '" x="' + (item.x + item.w / 2) + '" y="' + (item.y + item.h / 2 + (c.is_mcu ? -2 : 3)) + '">' + esc(c.designator) + "</text>" +
        (c.is_mcu ? '<text class="cv-s" x="' + (item.x + item.w / 2) + '" y="' + (item.y + item.h / 2 + 11) + '">MCU</text>' : "") +
        "</g>";
    }).join("");

    var fx = "";
    if (focusPart && geom.boxes[focusPart]) {
      var fb = geom.boxes[focusPart];
      var ft = tones[focusPart] || "warn";
      var x = fb.x - 5, y = fb.y - 5, w = fb.w + 10, h = fb.h + 10, s = 7;
      var d = "M" + x + " " + (y + s) + " V" + y + " H" + (x + s) +
        " M" + (x + w - s) + " " + y + " H" + (x + w) + " V" + (y + s) +
        " M" + (x + w) + " " + (y + h - s) + " V" + (y + h) + " H" + (x + w - s) +
        " M" + (x + s) + " " + (y + h) + " H" + x + " V" + (y + h - s);
      fx = '<rect class="cv-pulse ' + ft + '" x="' + (fb.x - 3) + '" y="' + (fb.y - 3) + '" width="' + (fb.w + 6) + '" height="' + (fb.h + 6) + '" rx="7"/>' +
        '<path class="cv-reticle ' + ft + '" d="' + d + '"/>';
    }

    var holes = [[24, 24], [536, 24], [24, 196], [536, 196]].map(function (h) {
      return '<circle class="cv-hole" cx="' + h[0] + '" cy="' + h[1] + '" r="6"/>';
    }).join("");

    return '<svg id="' + svgId + '" viewBox="' + curVb + '" role="img" aria-label="工程真实器件定位预览">' +
      '<rect class="cv-board" x="8" y="8" width="544" height="204" rx="14"/>' +
      holes + wiresHtml + partsHtml + fx +
      '<text class="cv-s" x="280" y="207">' + esc(caption) + "</text>" +
      "</svg>";
  }

  /* =========================================================
   * 6. 页面渲染：1. 电路体检
   * ========================================================= */
  function renderCheckPage() {
    var incomplete = isIncompleteProject();
    $("p-check").classList.toggle("orphan-mode", incomplete);
    $("orphanCard").classList.toggle("hidden", !incomplete);

    var data = S.analyzeData;
    var ana = data && data.analysis;

    if (!ana) {
      $("hero").innerHTML = '<div class="hero-main"><div class="hero-line"><b class="hero-name">尚未加载工程</b></div>' +
        '<div class="hero-badges"><span class="chip">请从左上角下拉选择公开样例或打开本地工程</span></div></div>' +
        '<div class="hero-kpis"><div class="kpi"><b>—</b><span>器件</span></div><div class="kpi"><b>—</b><span>网络</span></div><div class="kpi"><b>—</b><span>层板</span></div></div>';
      $("diagList").innerHTML = '<div class="empty"><b>还没有可诊断的内容</b>选择一个工程后将自动读取原理图网表并执行体检。</div>';
      $("canvasBox").innerHTML = '<div class="empty" style="border:0;background:transparent"><b>暂无坐标数据</b></div>';
      $("savingCard").innerHTML = "";
      return;
    }

    if (incomplete) {
      renderIncompleteGuide(ana);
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

    $("hero").innerHTML =
      '<div class="hero-main">' +
        '<div class="hero-line"><b class="hero-name">' + esc(ana.project_name) + "</b>" +
          mcuLine +
          '<button class="btn ok sm" id="btnMcu" type="button">换主控</button>' +
        "</div>" +
        editRow +
        '<div class="hero-badges">' + vChip + cChip + iChip + pcbChip + "</div>" +
      "</div>" +
      '<div class="hero-kpis">' +
        '<div class="kpi"><b>' + ana.component_count + "</b><span>器件</span></div>" +
        '<div class="kpi"><b>' + ana.net_count + "</b><span>网络</span></div>" +
        '<div class="kpi"><b>' + (ana.pcb_layers !== null && ana.pcb_layers !== undefined ? ana.pcb_layers : "—") + "</b><span>层板</span></div>" +
      "</div>";

    if ($("btnMcu")) $("btnMcu").onclick = function () { S.mcuEdit = true; renderCheckPage(); };
    if ($("mcuCancel")) $("mcuCancel").onclick = function () { S.mcuEdit = false; renderCheckPage(); };
    if ($("mcuOk")) $("mcuOk").onclick = function () {
      var val = $("mcuSel").value.trim();
      if (!val) return;
      S.mcuOverride = val;
      S.mcuEdit = false;
      loadProject(S.projectPath, val);
    };

    // 2. 诊断列表
    $("diagCount").textContent = "阻断 " + badN + " 条 · 建议 " + warnN + " 条";
    if (!cards.length) {
      $("diagList").innerHTML = '<div class="empty"><b>没有发现问题</b>当前工程原理图拓扑与网表检查全部通过。</div>';
    } else {
      $("diagList").innerHTML = cards.map(function (it) {
        var chip = it.severity === "bad" ? '<span class="chip bad">阻断</span>'
          : (it.severity === "info" ? '<span class="chip">提示</span>' : '<span class="chip warn">建议</span>');
        var active = S.locateId === it.id ? " active" : "";
        return '<article class="diag' + active + '" tabindex="0" data-diag="' + esc(it.id) + '" data-part="' + esc(it.target_part || "") + '" data-sev="' + esc(it.severity) + '">' +
          '<div class="diag-top">' + chip + "<h3>" + esc(it.title) + "</h3></div>" +
          "<p>" + esc(it.why) + "</p>" +
          '<p class="fix"><b>怎么改</b>' + esc(it.fix) + "</p>" +
          '<div class="diag-foot"><span class="mono">' + esc(it.meta) + "</span>" +
            (it.target_part ? '<button class="btn ghost sm" data-locate="' + esc(it.id) + '" data-part="' + esc(it.target_part) + '" type="button">定位</button>' : "") +
          "</div></article>";
      }).join("");
    }

    // 3. 右栏真实坐标画布定位预览
    var tones = {};
    var focusPart = null;
    if (S.locatePart) {
      var curCard = cards.find(function (c) { return c.id === S.locateId; });
      var tone = curCard ? (curCard.severity === "bad" ? "bad" : "warn") : "ok";
      tones[S.locatePart] = tone;
      focusPart = S.locatePart;
      $("canvasTip").textContent = "已定位：" + S.locatePart + (curCard ? " · " + curCard.title : " · 器件高亮");
    } else {
      $("canvasTip").textContent = cards.length
        ? "点左边诊断的「定位」，或直接点击画布中的任意器件。"
        : "直接点击画布中的任意器件（如 U1），即可聚焦并联动嘉立创定位。";
    }
    var preview = ana.layout_preview || { components: [], wires: [], bounds: {} };
    if (!(preview.components || []).length) {
      $("canvasBox").innerHTML = '<div class="empty" style="border:0;background:transparent"><b>暂无可绘制器件坐标</b></div>';
    } else {
      $("canvasBox").innerHTML = renderBoardSvg(preview, tones, ana.project_name + " · " + (mcu ? mcu.name : "无主控"), "cvSvg", focusPart) +
        '<button class="cv-reset hidden" id="cvReset" type="button">复位视图</button>';
      var focusRect = focusPart && LAYOUT_CACHE.cvSvg ? LAYOUT_CACHE.cvSvg[focusPart] : null;
      animateViewBox("cvSvg", focusRect ? focusBoxForRect(focusRect) : DEFAULT_VB, "cvReset");
    }
    updateSyncButton();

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

    $("orphanOpen").onclick = openPathModal;
    if ($("orphanFallback")) {
      $("orphanFallback").onclick = function () {
        loadProject(S.examples[0].path);
      };
    }
  }

  function updateSyncButton() {
    var btn = $("btnSync");
    if (!btn || S.syncing) return;
    var off = isIncompleteProject() || !S.locatePart;
    btn.classList.remove("ok");
    btn.classList.toggle("is-off", off);
    btn.title = off ? "先点诊断「定位」或直接点击画布中的任意器件" : "将高亮同步到嘉立创真实画布";
    btn.textContent = "同步到嘉立创画布";
  }

  /* =========================================================
   * 7. 页面渲染：2. 代码与报告（4 项核心产物 + 折叠高级功能）
   * ========================================================= */
  var FILES = [
    { id: "pins", title: "引脚定义头文件", name: "board_pins.h", key: "board_pins_h", desc: "经原理图网表逐行核对的芯片引脚宏定义" },
    { id: "bringup", title: "上电自检代码", name: "bringup_test.c", key: "bringup_test_c", desc: "焊接完成后验证引脚、I2C 与 SPI 连通性的最小测试程序" },
    { id: "report", title: "工程诊断报告", name: "report.md", key: "report_md", desc: "器件总览、主控引脚映射与立创贴片库分布" },
    { id: "trace", title: "核验与编译日志", name: "verify_trace.log", key: "verify_trace_raw", desc: "安全门禁、零幻觉核对与本机 C 编译记录" }
  ];

  var ADV_FEATURES = [
    {
      id: "adv:power_safety",
      featureId: "power_safety",
      title: "上电前安全核查",
      name: "power_safety_checklist.md",
      lang: "report",
      desc: "通电前电源对地短路测量顺序、上下拉状态与调试口接线核对"
    },
    {
      id: "adv:peripheral_driver",
      featureId: "peripheral_driver",
      title: "外设驱动模板",
      name: "peripheral_drivers_template.c",
      lang: "pins",
      desc: "基于识别出的传感器与总线，生成可直接补全业务的初始化驱动模板"
    },
    {
      id: "adv:bom_optimize",
      featureId: "bom_optimize",
      title: "BOM 优化与替代建议",
      name: "bom_optimization.md",
      lang: "report",
      desc: "排查立创扩展库阻容合并方案与常用器件替代型号"
    }
  ];

  var AGENT_TOOLTIP_TEXT = "兼容支持 Skill / CLI 的本地 Agent / Harness，如 DeepSeek Harness (dsh)、WorkBuddy、Antigravity、OpenAI Codex、Claude Code 等";

  function advCacheKey(featureId) {
    return (S.projectPath || "") + "::" + (S.mcuOverride || "") + "::" + featureId;
  }

  function renderCompilerHint() {
    var needHint = !!(S.status && S.status.c_compiler_available === false && !S.compilerHintDismissed);
    var msgHtml = '<span class="dot gray"></span>' +
      '<span class="env-hint-msg">未检测到 C 编译器，已自动启用本地语法核对，核心功能均可正常使用；如需解锁真机编译验证，请双击项目文件夹中的 <code>setup_tools\\一键安装_C编译器_SDCC.bat</code>。</span>' +
      '<button class="env-hint-close" type="button" data-dismiss-compiler-hint="1" title="暂不提醒" aria-label="关闭提示">×</button>';
    ["compilerHint", "codeCompilerHint"].forEach(function (elId) {
      var box = $(elId);
      if (!box) return;
      box.classList.toggle("hidden", !needHint);
      box.innerHTML = needHint ? msgHtml : "";
    });
  }

  function wrapLines(html) {
    return html.split("\n").map(function (line) { return '<span class="cl">' + (line || " ") + "</span>"; }).join("");
  }

  function highlightCode(text, id) {
    if (id === "pins" || id === "bringup") {
      var re = /(\/\*[\s\S]*?\*\/|\/\/[^\n]*)|("(?:\\.|[^"\\])*")|(^[ \t]*#[ \t]*\w+)|(\b0x[0-9a-fA-F]+U?\b|\b\d+U?\b)|\b(static|void|int|unsigned|char|const|return|if|while|for)\b|\b(P[A-E]\d{1,2})\b|\b(PASS|FAIL)\b|\b([A-Za-z_]\w*)(?=\s*\()/gm;
      var out = "", last = 0, m;
      while ((m = re.exec(text)) !== null) {
        if (m.index > last) out += esc(text.slice(last, m.index));
        var s = esc(m[0]);
        if (m[1]) out += '<span class="tk-cm">' + s + "</span>";
        else if (m[2]) out += '<span class="tk-str">' + s + "</span>";
        else if (m[3]) out += '<span class="tk-pp">' + s + "</span>";
        else if (m[4]) out += '<span class="tk-num">' + s + "</span>";
        else if (m[5]) out += '<span class="tk-kw">' + s + "</span>";
        else if (m[6]) out += '<span class="tk-pin">' + s + "</span>";
        else if (m[7]) out += '<span class="' + (m[7] === "PASS" ? "tk-ok" : "tk-bad") + '">' + s + "</span>";
        else if (m[8]) out += '<span class="tk-fn">' + s + "</span>";
        last = re.lastIndex;
      }
      if (last < text.length) out += esc(text.slice(last));
      return wrapLines(out);
    }
    if (id === "report") {
      var mre = /^(#{1,3} .*)$|(^- )|(PASS|FAIL)/gm;
      var mout = "", mlast = 0, mm;
      while ((mm = mre.exec(text)) !== null) {
        if (mm.index > mlast) mout += esc(text.slice(mlast, mm.index));
        var ms = esc(mm[0]);
        if (mm[1]) mout += '<span class="tk-kw">' + ms + "</span>";
        else if (mm[2]) mout += '<span class="tk-cm">' + ms + "</span>";
        else if (mm[3]) mout += '<span class="' + (ms === "PASS" ? "tk-ok" : "tk-bad") + '">' + ms + "</span>";
        mlast = mre.lastIndex;
      }
      if (mlast < text.length) mout += esc(text.slice(mlast));
      return wrapLines(mout);
    }
    return wrapLines(esc(text));
  }

  function renderTraceTimeline(gen) {
    var art = (gen && gen.artifacts) || {};
    var steps = art.verify_trace || [];
    var ver = gen && gen.verification;
    var syn = gen && gen.syntax_check;
    var intercepts = steps.filter(function (s) { return s.kind === "intercept"; }).length;

    var kpis =
      '<div class="trace-kpis">' +
        '<div class="trace-kpi ' + (intercepts ? "bad" : "ok") + '"><b>' + intercepts + " 次</b><span>门禁拦截</span></div>" +
        '<div class="trace-kpi ' + (ver && ver.ok ? "ok" : "bad") + '"><b>' + (ver ? (ver.checked_pins + "/" + ver.expected_signal_pins) : "—") + "</b><span>引脚核对</span></div>" +
        '<div class="trace-kpi ' + (syn && syn.ok ? "ok" : "bad") + '"><b>' + (syn ? (syn.ok ? "通过" : "失败") : "—") + "</b><span>" + esc((syn && syn.compiler) || "C 语法") + "</span></div>" +
        '<div class="trace-kpi"><b>' + (gen && gen.pcb_skipped ? "已跳过" : "完整") + "</b><span>PCB 检查</span></div>" +
      "</div>";

    var tlHtml = steps.map(function (it, idx) {
      var delay = (idx * 40) + "ms";
      if (it.kind !== "intercept") {
        return '<div class="tl-item ' + esc(it.kind) + '" style="animation-delay:' + delay + '">' +
          '<span class="tl-dot"></span>' +
          '<div class="tl-row"><span class="t">' + esc(it.t) + '</span><span class="ttl">' + esc(it.title) + "</span></div></div>";
      }
      var jumpHtml = it.jump ? '<div><button class="link tl-jump" type="button" data-jump="' + esc(it.jump) + '">前往电路体检查看 →</button></div>' : "";
      return '<div class="tl-item intercept" style="animation-delay:' + delay + '">' +
        '<span class="tl-dot"></span><div class="tl-card">' +
          '<div class="tl-card-head"><span class="chip bad">拦截</span><b>' + esc(it.title) + '</b><span class="t">' + esc(it.t) + "</span></div>" +
          '<div class="tl-flow">' +
            '<div class="tl-stage bad"><span class="cap">拦截原因</span>' + esc(it.reason || "") + "</div>" +
            '<div class="tl-arrow">→</div>' +
            '<div class="tl-stage warn"><span class="cap">处理方式</span>' + esc(it.fix || "") + "</div>" +
            '<div class="tl-arrow">→</div>' +
            '<div class="tl-stage ' + (it.resultOk ? "ok" : "bad") + '"><span class="cap">校验结果</span>' + esc(it.result || "") + jumpHtml + "</div>" +
          "</div></div></div>";
    }).join("");

    $("traceView").innerHTML = kpis + '<div class="tl">' + tlHtml + "</div>";
  }

  function renderCodePage() {
    renderCompilerHint();
    var coreHtml = FILES.map(function (f) {
      return '<button class="file' + (S.file === f.id ? " active" : "") + '" data-file="' + f.id + '" type="button">' +
        '<div class="file-head-row"><span class="f-title">' + esc(f.title) + '</span><span class="f-name">' + esc(f.name) + '</span></div>' +
        '<div class="d">' + esc(f.desc) + "</div></button>";
    }).join("");

    var advActive = ADV_FEATURES.some(function (a) { return a.id === S.file; });
    var advItemsHtml = S.advPanelOpen
      ? '<div class="adv-list" id="advFeatureList">' + ADV_FEATURES.map(function (a) {
          return '<button class="file adv-item' + (S.file === a.id ? " active" : "") + '" data-file="' + esc(a.id) + '" type="button">' +
            '<div class="file-head-row"><span class="f-title">' + esc(a.title) + '</span></div>' +
            '<div class="d">' + esc(a.desc) + "</div></button>";
        }).join("") + "</div>"
      : "";

    var advSectionHtml = '<div class="file-sep"></div>' +
      '<button class="adv-group-toggle" id="advGroupToggle" data-role="adv-toggle" type="button" aria-expanded="' + (S.advPanelOpen ? "true" : "false") + '">' +
        '<span class="adv-caret">' + (S.advPanelOpen ? "▾" : "▸") + '</span>' +
        '<span>高级功能</span>' +
        '<span class="adv-subtag">' + (advActive ? "已选" : "按需展开") + "</span>" +
      "</button>" + advItemsHtml;

    $("fileList").innerHTML = coreHtml + advSectionHtml;

    var advItem = ADV_FEATURES.find(function (a) { return a.id === S.file; });
    var act = S.modelsState && S.modelsState.active;
    var hasModel = !!(act && act.id && act.model);

    if (advItem) {
      $("advBanner").classList.remove("hidden");
      $("traceSeg").classList.add("hidden");
      $("traceView").classList.add("hidden");
      $("btnLlmGen").classList.add("hidden");
      $("fName").innerHTML = '<span class="n-title">' + esc(advItem.title) + '</span><span class="n-file">' + esc(advItem.name) + "</span>";
      $("fName").dataset.filename = advItem.name;
      $("fDesc").textContent = advItem.desc;

      var cached = S.advCache[advCacheKey(advItem.featureId)];
      var advBtn = $("btnAdvGen");
      advBtn.classList.toggle("hidden", !hasModel);
      advBtn.disabled = S.advRunning || isIncompleteProject() || !S.projectPath;
      if (S.advRunning) {
        advBtn.innerHTML = '<svg class="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke-dasharray="26 12"/></svg><span>生成中…</span>';
      } else {
        advBtn.textContent = cached ? ("重新生成 (" + act.model + ")") : ("立即生成 (" + (act ? act.model : "") + ")");
      }

      if (!hasModel) {
        $("codeBox").classList.add("hidden");
        $("codeBox").dataset.raw = "";
        $("advGuideView").classList.remove("hidden");
        $("advGuideView").innerHTML =
          '<div class="adv-guide-box">' +
            "<h3>" + esc(advItem.title) + "</h3>" +
            '<p class="adv-g-desc">' + esc(advItem.desc) + "</p>" +
            '<div class="adv-g-warn">需接入大模型 · 结果仅供参考，通电与打样前请人工复核</div>' +
            '<div class="adv-g-agent">正在使用 <span class="agent-term">Agent / Harness<button class="qmark tip-trigger" type="button" aria-label="查看兼容的 Agent 与 Harness 列表">?<span class="tip-pop" role="tooltip">' + esc(AGENT_TOOLTIP_TEXT) + "</span></button></span>？无需在此配置 API，直接向你的 Agent 点名索要即可。</div>" +
            '<div class="adv-g-acts">' +
              '<button class="btn sm" type="button" data-go-model="1">去配置模型</button>' +
              '<button class="btn ghost sm" type="button" data-back-core="1">返回本地产物</button>' +
            "</div>" +
          "</div>";
        return;
      }

      if (cached && cached.content) {
        $("advGuideView").classList.add("hidden");
        $("codeBox").classList.remove("hidden");
        $("codeBox").innerHTML = highlightCode(cached.content, advItem.lang);
        $("codeBox").dataset.raw = cached.content;
      } else {
        $("codeBox").classList.add("hidden");
        $("codeBox").dataset.raw = "";
        $("advGuideView").classList.remove("hidden");
        $("advGuideView").innerHTML =
          '<div class="adv-guide-box">' +
            "<h3>" + esc(advItem.title) + "</h3>" +
            '<p class="adv-g-desc">' + esc(advItem.desc) + "。将基于当前工程真实解析的网表、引脚与 BOM 摘要生成，绝不脱离网表编造。</p>" +
            '<div class="adv-g-warn">当前模型：' + esc(act.model) + " · 结果仅供参考，通电与打样前请人工复核</div>" +
            '<div class="adv-g-acts">' +
              '<button class="btn sm" type="button" data-run-adv="' + esc(advItem.featureId) + '"' + (S.advRunning || isIncompleteProject() || !S.projectPath ? " disabled" : "") + ">" + (S.advRunning ? "生成中…" : "开始生成") + "</button>" +
            "</div>" +
          "</div>";
      }
      return;
    }

    $("advBanner").classList.add("hidden");
    $("advGuideView").classList.add("hidden");
    $("btnAdvGen").classList.add("hidden");
    $("btnLlmGen").classList.remove("hidden");

    var llmBtn = $("btnLlmGen");
    if (llmBtn) {
      var cannotRun = S.llmRunning || isIncompleteProject() || !S.projectPath;
      llmBtn.disabled = cannotRun;
      if (S.llmRunning) {
        llmBtn.innerHTML = '<svg class="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke-dasharray="26 12"/></svg><span>AI 生成中…</span>';
      } else {
        llmBtn.textContent = (act && act.model) ? ("AI 增强生成 (" + act.model + ")") : "AI 增强生成";
      }
      llmBtn.title = (act && act.model)
        ? ("调用已配置模型 " + act.model + " 增强重写并通过零幻觉逐行校验")
        : "尚未配置大模型密钥 · 点击前往「模型设置」";
    }

    var cur = FILES.find(function (f) { return f.id === S.file; }) || FILES[0];
    $("fName").innerHTML = '<span class="n-title">' + esc(cur.title) + '</span><span class="n-file">' + esc(cur.name) + "</span>";
    $("fName").dataset.filename = cur.name;
    $("fDesc").textContent = cur.desc;

    var gen = S.generateData;
    var art = (gen && gen.artifacts) || {};
    var raw = art[cur.key] || "";
    var isTrace = S.file === "trace" && !!(art.verify_trace && art.verify_trace.length);

    $("traceSeg").classList.toggle("hidden", !isTrace);
    Array.prototype.forEach.call($("traceSeg").querySelectorAll("button"), function (b) {
      b.classList.toggle("active", b.getAttribute("data-tmode") === S.traceMode);
    });

    if (!gen) {
      $("traceView").classList.add("hidden");
      $("codeBox").classList.remove("hidden");
      $("codeBox").innerHTML = '<span class="cl"><span class="tk-cm">/* 还没有运行生成。点击右上角「一键体检」获取真实生成结果。 */</span></span>';
      $("codeBox").dataset.raw = "";
      return;
    }

    if (isTrace) {
      renderTraceTimeline(gen);
      var showTl = S.traceMode === "timeline";
      $("traceView").classList.toggle("hidden", !showTl);
      $("codeBox").classList.toggle("hidden", showTl);
      $("codeBox").dataset.raw = raw;
      if (!showTl) $("codeBox").innerHTML = highlightCode(raw, "trace");
      return;
    }

    $("traceView").classList.add("hidden");
    $("codeBox").classList.remove("hidden");
    if (!raw) {
      var msg = gen.blocked
        ? "/* 当前工程被安全门禁阻断，请查看 report.md 与 verify_trace.log 了解阻断原因。 */"
        : "/* 当前文件无内容 */";
      $("codeBox").innerHTML = '<span class="cl"><span class="tk-cm">' + esc(msg) + "</span></span>";
      $("codeBox").dataset.raw = "";
    } else {
      $("codeBox").innerHTML = highlightCode(raw, S.file);
      $("codeBox").dataset.raw = raw;
    }
  }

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
      var v1Cand = list.find(function (x) { return x.path.indexOf("v1") >= 0; });
      var v2Cand = list.find(function (x) { return x.path.indexOf("v2") >= 0; });
      S.v1Path = (v1Cand ? v1Cand.path : list[0].path);
      S.v2Path = (v2Cand ? v2Cand.path : (list[1] ? list[1].path : list[0].path));
    }
    if (S.v1Path) $("selV1").value = S.v1Path;
    if (S.v2Path) $("selV2").value = S.v2Path;
  }

  function renderDiffPage() {
    renderDiffSelectors();
    var d = S.diffData;
    if (!d) {
      $("cmpKpis").innerHTML =
        '<div class="kpi-card"><b>—</b><span>器件新增</span></div>' +
        '<div class="kpi-card"><b>—</b><span>器件移除</span></div>' +
        '<div class="kpi-card"><b>—</b><span>参数变更</span></div>' +
        '<div class="kpi-card"><b>—</b><span>主控换脚</span></div>';
      $("chgCount").textContent = "等待对比";
      $("chgList").innerHTML = '<div class="empty"><b>选择 V1 和 V2 后点击「对比两版」</b>会自动过滤纯坐标与 ticket 噪音。</div>';
      $("diffCanvas").innerHTML = '<div class="empty" style="border:0;background:transparent"><b>暂无对比视图</b></div>';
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
        detail: detail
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
          '<div class="d">' + esc(it.detail) + '</div><div class="mono">ref=' + esc(it.ref) + "</div></div>" +
          '<button class="btn ghost sm" type="button">定位</button></div>';
      }).join("");
    }
    $("noiseHint").innerHTML = '<div class="noise-hint"><span>已自动忽略纯坐标移动与 ticket 递增噪音</span></div>';

    var tones = {};
    var focusPart = null;
    if (S.hlAll) {
      items.forEach(function (it) { if (!tones[it.ref]) tones[it.ref] = it.tone; });
    } else if (S.hlPart) {
      tones[S.hlPart] = S.hlTone || "warn";
      focusPart = S.hlPart;
    }

    var preview = d.v2_layout_preview || { components: [], wires: [], bounds: {} };
    $("diffCanvas").innerHTML = renderBoardSvg(preview, tones, d.v1_project + " → " + d.v2_project, "cvSvgDiff", focusPart) +
      '<button class="cv-reset hidden" id="cvDiffReset" type="button">复位视图</button>';
    var focusRect = focusPart && LAYOUT_CACHE.cvSvgDiff ? LAYOUT_CACHE.cvSvgDiff[focusPart] : null;
    animateViewBox("cvSvgDiff", focusRect ? focusBoxForRect(focusRect) : DEFAULT_VB, "cvDiffReset");
    $("diffCanvasTip").textContent = Object.keys(tones).length
      ? "已高亮：" + Object.keys(tones).join("、")
      : "点变更项的「定位」或右上角「画布高亮改动」";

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

  function cropSlotHtml(it) {
    var hasImg = !!it.crop_image_url;
    var hasSvg = !!it.crop_svg;
    var hasRegion = !!it.crop_region;
    var stageBody = "";
    var badgeText = "局部坐标视口";
    if (hasImg) {
      stageBody = '<img src="' + esc(it.crop_image_url) + '" alt="' + esc(it.name) + ' 局部实景裁切">';
      badgeText = "实景截图";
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
    if (!S.layOn) {
      box.innerHTML = '<div class="empty"><b>图面体检已停用</b>主流程不受影响，体检、代码生成与校验均可正常运行。</div>';
      return;
    }
    if (!S.layData) {
      box.innerHTML = '<div class="empty"><b>正在准备图面体检数据…</b></div>';
      return;
    }
    if (S.layData.pcb_skipped && S.layKind === "pcb") {
      box.innerHTML = '<div class="empty"><b>当前工程未含 PCB 板图（已跳过 PCB 检查）</b>' +
        esc(S.layData.message || "仅包含原理图时，主流程完全正常，无需阻断。") + "</div>";
      return;
    }
    var items = S.layData.items || [];
    if (!items.length) {
      box.innerHTML = '<div class="empty"><b>暂无扫描项</b>' + esc(S.layData.message || "") + "</div>";
      return;
    }
    box.innerHTML = '<div class="lay-grid">' + items.map(function (it, i) {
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
    }).join("") + "</div>";
  }

  /* =========================================================
   * 10. 页面渲染：5. 模型设置（真实配置 + sk-sp- 错配拦截）
   * ========================================================= */
  function presetMeta(pid) {
    return (S.modelsState.presets || []).find(function (p) { return p.id === pid; }) || (S.modelsState.presets || [])[0];
  }

  function renderModelsPage() {
    var st = S.modelsState || { active: null, configured: [], presets: [] };
    var cfg = st.configured || [];
    var actId = st.active && st.active.id;
    $("cfgCount").textContent = cfg.length ? (cfg.length + " 个 · 点击卡片切换当前生效 · 密钥仅保存于本机") : "密钥仅保存于本机";

    if (!cfg.length) {
      $("cfgList").innerHTML = '<div class="dashed">暂未保存 API 模型；可在下方添加，或直接滑到底部通过本地 AI Agent 免填 API 使用。</div>';
    } else {
      $("cfgList").innerHTML = cfg.map(function (m) {
        var isAct = actId === m.id;
        var isEd = S.editing === m.id;
        var mList = m.models || [];
        var curModel = (isAct && st.active && st.active.model) ? st.active.model : (mList[0] || "");
        var modelPickHtml = mList.length > 1
          ? '<select class="select model-pick" data-model-pick="' + esc(m.id) + '" title="切换当前选用的模型 ID">' +
            mList.map(function (mn) {
              return '<option value="' + esc(mn) + '"' + (mn === curModel ? " selected" : "") + ">" + esc(mn) + "</option>";
            }).join("") + "</select>"
          : "";
        return '<div class="mrow clickable' + (isAct ? " is-active" : "") + '" data-mid="' + esc(m.id) + '" title="' + (isAct ? "当前生效模型" : "点击设为当前生效模型") + '">' +
          '<div class="info"><div class="mtop"><b>' + esc(m.name) + "</b>" +
            (isAct ? '<span class="chip ok">✓ 当前生效</span>' : '<span class="chip">点击切换</span>') +
            (m.is_subscription ? '<span class="tag">订阅套餐</span>' : "") +
            (isEd ? '<span class="chip ink">编辑中</span>' : "") +
          '</div><div class="sub">' + esc(mList.join(" · ") || "默认模型") +
            " · " + esc(m.base_url) + " · 密钥 " + esc(m.key_masked || "已保存") + "</div></div>" +
          '<div class="acts">' +
            modelPickHtml +
            '<button class="btn ghost sm" data-test="' + esc(m.id) + '" type="button">测试连接</button>' +
            '<button class="btn quiet sm" data-edit="' + esc(m.id) + '" type="button">编辑</button>' +
            '<button class="btn danger sm" data-del="' + esc(m.id) + '" type="button">删除</button>' +
          "</div></div>";
      }).join("");
    }

    var sel = $("pProvider");
    var curVal = sel.value;
    sel.innerHTML = (st.presets || []).map(function (p) {
      return '<option value="' + esc(p.id) + '">' + esc(p.name) + "</option>";
    }).join("");
    if (curVal) sel.value = curVal;
    updateSubQuickButtons();

    var appDir = (st && st.app_dir) || (S.status && S.status.app_dir) || "";
    if ($("appDirPath")) {
      $("appDirPath").textContent = appDir || "未获取到程序目录";
    }
  }

  function updateSubQuickButtons() {
    var wrap = $("subQuickWrap");
    if (!wrap) return;
    var p = presetMeta($("pProvider").value);
    if (!p || !p.subscription_endpoints) { wrap.innerHTML = ""; return; }
    var sub = p.subscription_endpoints;
    wrap.innerHTML = '<span class="sub-quick">' +
      '<button class="link" type="button" data-sub-url="' + esc(sub.openai) + '">填入 OpenAI 订阅端点</button>' +
      '<button class="link" type="button" data-sub-url="' + esc(sub.anthropic) + '">填入 Anthropic 订阅端点</button></span>';
  }

  function checkFormMismatch() {
    var key = S.form === "preset" ? $("pKey").value.trim() : $("cKey").value.trim();
    var pid = S.form === "preset" ? $("pProvider").value : "";
    var base = S.form === "preset" ? ($("advBase").value.trim() || ((presetMeta(pid) || {}).base_url || "")) : $("cBase").value.trim();
    var proto = S.form === "custom" ? $("cProto").value : null;
    var box = S.form === "preset" ? $("pGuard") : $("cGuard");
    if (!key) { box.innerHTML = ""; return; }

    Api.mutateModels({ action: "check_mismatch", api_key: key, base_url: base, provider_id: pid, protocol: proto }).then(function (res) {
      if (res.mismatch) {
        box.innerHTML = '<div class="guard"><span class="msg">' + esc(res.reason) + "</span>" +
          '<button class="btn ghost sm" id="fixMismatchBtn" type="button">改用订阅专属端点</button></div>';
        $("fixMismatchBtn").onclick = function () {
          if (S.form === "preset") {
            $("advBase").value = res.recommended_base_url;
            if (!S.advOpen) { S.advOpen = true; syncAdv(); }
          } else {
            $("cBase").value = res.recommended_base_url;
          }
          checkFormMismatch();
          toast("已切换为官方订阅专属端点，不会误走按量付费");
        };
      } else if (res.is_subscription_key) {
        box.innerHTML = '<div class="guard-ok">已匹配官方订阅专属端点，订阅套餐密钥不会按量计费。</div>';
      } else {
        box.innerHTML = "";
      }
    }).catch(function () {});
  }

  function renderModelCatalog() {
    var box = $("modelList");
    if (!S.formModels.length) {
      box.innerHTML = '<div class="dashed">目录为空时将使用预设默认模型 ID，也可点击下方手动添加。</div>';
      return;
    }
    box.innerHTML = S.formModels.map(function (m, i) {
      return '<div class="model-row"><input class="input" data-minput="' + i + '" value="' + esc(m) + '" spellcheck="false">' +
        '<button class="btn danger sm" data-mdel="' + i + '" type="button">删除</button></div>';
    }).join("");
  }

  function syncAdv() {
    $("advToggle").classList.toggle("open", S.advOpen);
    $("advBody").classList.toggle("hidden", !S.advOpen);
    $("advBaseField").classList.toggle("hidden", S.form === "custom");
  }

  function setFormMode(mode) {
    S.form = mode;
    Array.prototype.forEach.call($("formSeg").querySelectorAll("button"), function (b) {
      b.classList.toggle("active", b.getAttribute("data-form") === mode);
    });
    $("formPreset").classList.toggle("hidden", mode !== "preset");
    $("formCustom").classList.toggle("hidden", mode !== "custom");
    syncAdv();
  }

  function resetModelForm() {
    S.editing = null;
    $("formTitle").textContent = "添加模型";
    $("cancelEdit").classList.add("hidden");
    $("pKey").value = "";
    $("pKeyHint").textContent = "输入 API 密钥后点击保存，密钥只写入本机。";
    $("pGuard").innerHTML = "";
    $("cId").value = ""; $("cName").value = ""; $("cBase").value = ""; $("cProto").value = "openai"; $("cKey").value = "";
    $("cIdErr").textContent = ""; $("cGuard").innerHTML = "";
    var p = presetMeta($("pProvider").value);
    $("advBase").value = "";
    $("advBase").placeholder = p ? p.base_url : "";
    $("advRetry").value = "default";
    S.formModels = [];
    S.advOpen = false;
    setFormMode("preset");
    renderModelCatalog();
  }

  /* =========================================================
   * 11. 数据加载与动作调度
   * ========================================================= */
  function loadProject(path, mcu) {
    if (!path) return Promise.resolve();
    S.projectPath = path;
    return Api.analyze(path, mcu, false, null).then(function (anaRes) {
      S.analyzeData = anaRes;
      S.recentProjects = anaRes.recent_projects || S.recentProjects;
      S.locatePart = null;
      S.locateId = null;
      S.layData = null;
      S.layOpen = {};
      S.lastCheck = nowStr();
      if (anaRes.live_fallback_hint) toast(anaRes.live_fallback_hint, "warn");
      if (anaRes.analysis && anaRes.analysis.resolved_from_subdir) {
        toast("检测到传入子目录，已自动定位到工程根目录");
      }
      if (mcu) toast("已切换主控为 " + mcu);
      var incomplete = isIncompleteProject();
      if (incomplete) {
        S.generateData = null;
        renderTop(); renderCheckPage(); renderCodePage();
        if (S.page === "layout" && S.layOn) refreshLayoutCheck();
        return null;
      }
      return Api.generate(path, mcu, false, false).then(function (genRes) {
        S.generateData = genRes;
        S.ranOnce = true;
        renderTop(); renderCheckPage(); renderCodePage();
        if (S.page === "layout" && S.layOn) refreshLayoutCheck();
      });
    }).catch(function (err) {
      toast(err.message || "读取工程失败", "bad");
    });
  }

  var RUN_STEPS = ["读取工程", "识别主控", "核对引脚", "编译检查"];
  function runCheckAnimated() {
    if (S.running || !S.projectPath || isIncompleteProject()) return;
    S.running = true;
    var btn = $("btnRun"), bar = $("runBar");
    var segs = bar.querySelectorAll("i");
    btn.disabled = true;
    bar.classList.add("on");
    Array.prototype.forEach.call(segs, function (s) { s.classList.remove("done"); });

    var stepIdx = 0;
    function tick() {
      if (stepIdx < RUN_STEPS.length) {
        btn.innerHTML = '<span class="run-dot"></span>' + RUN_STEPS[stepIdx];
        if (segs[stepIdx]) segs[stepIdx].classList.add("done");
        stepIdx++;
        setTimeout(tick, 320);
      }
    }
    tick();

    Promise.all([
      Api.analyze(S.projectPath, S.mcuOverride, false, null),
      Api.generate(S.projectPath, S.mcuOverride, false, false)
    ]).then(function (pair) {
      S.analyzeData = pair[0];
      S.generateData = pair[1];
      S.recentProjects = pair[0].recent_projects || S.recentProjects;
      S.lastCheck = nowStr();
      S.ranOnce = true;
      setTimeout(function () {
        btn.innerHTML = "✓ 体检完成";
        Array.prototype.forEach.call(segs, function (s) { s.classList.add("done"); });
        setTimeout(function () {
          S.running = false;
          bar.classList.remove("on");
          renderTop(); renderCheckPage(); renderCodePage();
          var ana = S.analyzeData.analysis;
          toast("体检完成 · " + ana.component_count + " 器件 / " + ana.net_count + " 网络");
        }, 450);
      }, 650);
    }).catch(function (err) {
      S.running = false;
      bar.classList.remove("on");
      renderTop();
      toast(err.message || "体检执行失败", "bad");
    });
  }

  function refreshLayoutCheck() {
    if (!S.projectPath || !S.layOn) return;
    Api.layoutCheck(S.projectPath, S.layKind).then(function (res) {
      S.layData = res;
      renderLayoutPage();
    }).catch(function (err) {
      toast(err.message || "图面扫描失败", "bad");
    });
  }

  function runDiffNow() {
    if (!S.v1Path || !S.v2Path) { toast("请先选择 V1 与 V2 工程", "warn"); return; }
    Api.diff(S.v1Path, S.v2Path, false, null).then(function (res) {
      S.diffData = res;
      S.hlPart = null; S.hlAll = false;
      $("btnHlAll").textContent = "画布高亮改动";
      renderDiffPage();
      toast("改版对比完成");
    }).catch(function (err) {
      toast(err.message || "改版对比失败", "bad");
    });
  }

  function goPage(page) {
    S.page = page;
    Array.prototype.forEach.call(document.querySelectorAll("#nav .nav-item"), function (b) {
      b.classList.toggle("active", b.getAttribute("data-page") === page);
    });
    Array.prototype.forEach.call(document.querySelectorAll(".page"), function (s) {
      s.classList.toggle("active", s.getAttribute("data-page") === page);
    });
    renderTop();
    if (page === "diff" && !S.diffData && S.v1Path && S.v2Path) runDiffNow();
    if (page === "layout" && S.layOn && S.projectPath) refreshLayoutCheck();
    if (page === "model") renderModelsPage();
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  function refreshEdaStatus(showToast) {
    var now = Date.now();
    if (!showToast && (now - (S.lastStatusPoll || 0) < 5000)) return;
    S.lastStatusPoll = now;
    Api.getStatus().then(function (st) {
      if (st && st.ok) {
        S.status = st;
        renderTop();
        if (showToast) {
          var eda = st.eda || {};
          toast(eda.message || "已刷新嘉立创连接状态", eda.connected ? undefined : "warn");
        }
      }
    }).catch(function () {
      if (showToast) toast("刷新连接状态失败", "bad");
    });
  }

  function applySelectedPath(target, pathStr) {
    var clean = String(pathStr || "").trim().replace(/^["']+|["']+$/g, "");
    if (!clean) return;
    if (target === "v1" || target === "v2") {
      var label = clean.split(/[\\/]/).pop() || clean;
      S.customDiffProjects = S.customDiffProjects.filter(function (x) { return x.path !== clean; });
      S.customDiffProjects.unshift({ label: label, name: label, path: clean });
      if (target === "v1") S.v1Path = clean;
      else S.v2Path = clean;
      renderDiffSelectors();
      if (S.v1Path && S.v2Path && S.v1Path !== S.v2Path) runDiffNow();
      return;
    }
    S.mcuOverride = null;
    loadProject(clean, null).then(function () { goPage("check"); });
  }

  function openPathModal(target) {
    S.pickTarget = (typeof target === "string" && (target === "v1" || target === "v2")) ? target : "main";
    $("pathModal").classList.add("open");
    $("pathInput").value = "";
    $("pathHelp").className = "help";
    $("pathHelp").textContent = S.pickTarget === "main"
      ? "支持直接粘贴路径（自动去引号），或点下方系统选择框。"
      : ("正在为改版对比挑选「" + S.pickTarget.toUpperCase() + "」工程目录或 .eprj3 文件。");
    setTimeout(function () { $("pathInput").focus(); }, 40);
  }
  function closePathModal() { $("pathModal").classList.remove("open"); }

  function syncToEda(targets, projectPath, opts) {
    opts = opts || {};
    if (S.syncing) return Promise.resolve(null);
    var btn = opts.button || null;
    S.syncing = true;
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<svg class="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke-dasharray="26 12"/></svg><span>打开工程定位中…</span>';
    }
    return Api.highlight(targets, null, projectPath).then(function (res) {
      if (btn) {
        btn.disabled = false;
        btn.classList.add("ok");
        btn.innerHTML = res.offline ? "已预览定位" : "✓ 已跳转定位";
      }
      if (!(opts.silentOffline && res.offline)) {
        toast(res.message || "已定位", res.offline ? "warn" : undefined);
      }
      if (!res.offline) {
        Api.getStatus().then(function (st) {
          if (st && st.ok) {
            S.status = st;
            renderTop();
          }
        }).catch(function () {});
      }
      setTimeout(function () { S.syncing = false; updateSyncButton(); }, 1200);
      return res;
    }).catch(function (err) {
      S.syncing = false;
      if (btn) {
        btn.disabled = false;
        updateSyncButton();
      }
      toast(err.message || "画布同步失败", "warn");
      return null;
    });
  }

  /* =========================================================
   * 12. 事件绑定
   * ========================================================= */
  function bindEvents() {
    $("nav").addEventListener("click", function (e) {
      var b = e.target.closest(".nav-item");
      if (b) goPage(b.getAttribute("data-page"));
    });

    $("themeBtn").addEventListener("click", function () {
      applyTheme(S.theme === "dark" ? "light" : "dark", true);
    });

    $("modelChip").addEventListener("click", function () {
      goPage("model");
      var act = S.modelsState && S.modelsState.active;
      if (act && act.id) {
        var row = document.querySelector('#cfgList .mrow[data-mid="' + act.id + '"]');
        if (row) {
          row.scrollIntoView({ behavior: "smooth", block: "center" });
          row.classList.remove("ring-pulse"); void row.offsetWidth; row.classList.add("ring-pulse");
        }
      }
    });

    $("edaChip").addEventListener("click", function () {
      refreshEdaStatus(true);
    });
    window.addEventListener("focus", function () { refreshEdaStatus(false); });
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) refreshEdaStatus(false);
    });

    $("btnRun").addEventListener("click", runCheckAnimated);

    $("projBtn").addEventListener("click", function (e) {
      e.stopPropagation();
      renderProjectMenu();
      $("projMenu").classList.toggle("open");
    });
    $("projMenu").addEventListener("click", function (e) {
      var b = e.target.closest("[data-pick-path]");
      if (!b) return;
      var p = b.getAttribute("data-pick-path");
      $("projMenu").classList.remove("open");
      if (p === "__open__") openPathModal("main");
      else {
        S.mcuOverride = null;
        loadProject(p, null);
      }
    });
    document.addEventListener("click", function (e) {
      if (!e.target.closest(".proj-wrap")) $("projMenu").classList.remove("open");
    });

    $("pathCancel").addEventListener("click", closePathModal);
    $("pathModal").addEventListener("click", function (e) { if (e.target === this) closePathModal(); });
    $("pathOk").addEventListener("click", function () {
      var v = $("pathInput").value.trim().replace(/^["']+|["']+$/g, "");
      if (!v) {
        $("pathHelp").className = "help err";
        $("pathHelp").textContent = "请先填写工程目录或 .eprj3 文件路径。";
        return;
      }
      closePathModal();
      applySelectedPath(S.pickTarget, v);
    });
    $("pathInput").addEventListener("keydown", function (e) { if (e.key === "Enter") $("pathOk").click(); });

    function doNativePick(mode, target) {
      if (S.picking) return;
      var pickTarget = target || S.pickTarget || "main";
      S.picking = true;
      var lockBtns = [$("btnPickDir"), $("btnPickFile"), $("btnPickV1"), $("btnPickV2")];
      lockBtns.forEach(function (b) { if (b) b.disabled = true; });
      if ($("pathModal").classList.contains("open")) {
        $("pathHelp").className = "help";
        $("pathHelp").textContent = "请在弹出的系统窗口中选择…";
      } else {
        toast("请在弹出的系统选择框中挑选工程目录…");
      }
      Api.pickProject(mode).then(function (res) {
        if (res.dialog_unavailable) {
          if (!$("pathModal").classList.contains("open")) openPathModal(pickTarget);
          $("pathHelp").className = "help err";
          $("pathHelp").textContent = res.message;
          return;
        }
        if (res.cancelled || !res.path) return;
        $("pathInput").value = res.path;
        closePathModal();
        applySelectedPath(pickTarget, res.path);
      }).catch(function (err) {
        if ($("pathModal").classList.contains("open")) {
          $("pathHelp").className = "help err";
          $("pathHelp").textContent = err.message || "打开系统选择框失败";
        } else {
          toast(err.message || "打开系统选择框失败", "bad");
        }
      }).finally(function () {
        S.picking = false;
        lockBtns.forEach(function (b) { if (b) b.disabled = false; });
      });
    }
    $("btnPickDir").addEventListener("click", function () { doNativePick("dir", S.pickTarget); });
    $("btnPickFile").addEventListener("click", function () { doNativePick("file", S.pickTarget); });
    $("btnPickV1").addEventListener("click", function () { doNativePick("dir", "v1"); });
    $("btnPickV2").addEventListener("click", function () { doNativePick("dir", "v2"); });

    // 诊断 ↔ 画布预览双向联动
    $("diagList").addEventListener("click", function (e) {
      var b = e.target.closest("[data-locate]");
      if (!b) return;
      S.locateId = b.getAttribute("data-locate");
      S.locatePart = b.getAttribute("data-part");
      renderCheckPage();
      toast("已定位到 " + S.locatePart);
      var eda = S.status && S.status.eda;
      if (!S.syncing && eda && eda.cli_found && S.projectPath && !isIncompleteProject() && S.locatePart) {
        syncToEda({ components: [S.locatePart] }, S.projectPath, { button: $("btnSync"), silentOffline: false });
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
        animateViewBox("cvSvg", DEFAULT_VB, "cvReset");
        return;
      }
      var node = e.target.closest("[data-part]");
      if (!node) return;
      var pid = node.getAttribute("data-part");
      var cards = (S.analyzeData && S.analyzeData.diagnostics_cards) || [];
      var match = cards.find(function (c) { return c.target_part === pid; });
      S.locatePart = pid;
      S.locateId = match ? match.id : null;
      renderCheckPage();
      if (match) {
        var cardEl = document.querySelector('#diagList .diag[data-diag="' + match.id + '"]');
        if (cardEl) cardEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      var eda = S.status && S.status.eda;
      if (!S.syncing && eda && eda.cli_found && S.projectPath && !isIncompleteProject()) {
        syncToEda({ components: [pid] }, S.projectPath, { button: $("btnSync"), silentOffline: false });
      } else {
        toast("已定位到 " + pid);
      }
    });

    $("btnSync").addEventListener("click", function () {
      if (S.syncing || isIncompleteProject() || !S.locatePart) {
        toast("先选一条带器件位号的诊断「定位」", "warn");
        return;
      }
      syncToEda({ components: [S.locatePart] }, S.projectPath, { button: $("btnSync") });
    });

    // 代码与报告
    function triggerAdvancedFeature(featureId) {
      if (S.advRunning || !S.projectPath || isIncompleteProject()) return;
      var act = S.modelsState && S.modelsState.active;
      if (!act || !act.id) {
        toast("尚未配置大模型密钥，请前往「模型设置」或直接向 Agent 索要", "warn");
        return;
      }
      S.advRunning = true;
      renderCodePage();
      toast("正在基于当前工程网表生成，请稍候…");
      Api.advancedFeature(S.projectPath, featureId, S.mcuOverride).then(function (res) {
        if (res.model_required) {
          renderCodePage();
          return;
        }
        S.advCache[advCacheKey(featureId)] = res;
        toast("生成完成（结果仅供参考，请人工复核）");
      }).catch(function (err) {
        toast(err.message || "高级功能生成失败", "bad");
      }).finally(function () {
        S.advRunning = false;
        renderCodePage();
      });
    }

    document.addEventListener("click", function (e) {
      if (e.target.closest("[data-dismiss-compiler-hint]")) {
        S.compilerHintDismissed = true;
        renderCompilerHint();
      }
    });

    $("fileList").addEventListener("click", function (e) {
      var tog = e.target.closest("#advGroupToggle");
      if (tog) {
        S.advPanelOpen = !S.advPanelOpen;
        renderCodePage();
        return;
      }
      var b = e.target.closest(".file");
      if (!b) return;
      S.file = b.getAttribute("data-file");
      renderCodePage();
    });
    $("advGuideView").addEventListener("click", function (e) {
      if (e.target.closest("[data-go-model]")) {
        goPage("model");
        return;
      }
      if (e.target.closest("[data-back-core]")) {
        S.file = "pins";
        renderCodePage();
        return;
      }
      var runBtn = e.target.closest("[data-run-adv]");
      if (runBtn) {
        triggerAdvancedFeature(runBtn.getAttribute("data-run-adv"));
      }
    });
    $("btnAdvGen").addEventListener("click", function () {
      var advItem = ADV_FEATURES.find(function (a) { return a.id === S.file; });
      if (advItem) triggerAdvancedFeature(advItem.featureId);
    });
    $("traceSeg").addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      S.traceMode = b.getAttribute("data-tmode");
      renderCodePage();
    });
    $("traceView").addEventListener("click", function (e) {
      var b = e.target.closest("[data-jump]");
      if (b) goPage(b.getAttribute("data-jump"));
    });
    $("btnLlmGen").addEventListener("click", function () {
      if (S.llmRunning || !S.projectPath || isIncompleteProject()) return;
      var act = S.modelsState && S.modelsState.active;
      if (!act || !act.id) {
        toast("请先配置并激活一个大模型密钥，再使用 AI 增强生成", "warn");
        goPage("model");
        return;
      }
      S.llmRunning = true;
      renderCodePage();
      toast("正在调用 " + (act.model || act.name) + " 进行 AI 增强生成与零幻觉自修复…");
      Api.generate(S.projectPath, S.mcuOverride, false, true).then(function (genRes) {
        S.generateData = genRes;
        S.ranOnce = true;
        renderTop();
        if (genRes.blocked) {
          toast("当前工程存在安全阻断，请先看「电路体检」修复问题", "bad");
        } else {
          toast("AI 增强生成完成，已通过零幻觉与语法校验");
        }
      }).catch(function (err) {
        toast(err.message || "AI 增强生成失败", "bad");
      }).finally(function () {
        S.llmRunning = false;
        renderCodePage();
      });
    });
    $("btnCopy").addEventListener("click", function () {
      var raw = $("codeBox").dataset.raw;
      if (!raw) { toast("当前没有可复制的内容", "warn"); return; }
      var fname = $("fName").dataset.filename || $("fName").textContent;
      copyText(raw, "已复制 " + fname, function () {
        var pre = $("codeBox");
        pre.classList.remove("flash"); void pre.offsetWidth; pre.classList.add("flash");
        setTimeout(function () { pre.classList.remove("flash"); }, 600);
      });
    });
    $("btnDl").addEventListener("click", function () {
      var raw = $("codeBox").dataset.raw;
      if (!raw) { toast("当前没有可下载的内容", "warn"); return; }
      var fname = $("fName").dataset.filename || $("fName").textContent;
      downloadText(fname, raw);
    });

    // 改版对比
    $("selV1").addEventListener("change", function () {
      S.v1Path = this.value;
      if (S.diffData && S.v1Path && S.v2Path && S.v1Path !== S.v2Path) runDiffNow();
    });
    $("selV2").addEventListener("change", function () {
      S.v2Path = this.value;
      if (S.diffData && S.v1Path && S.v2Path && S.v1Path !== S.v2Path) runDiffNow();
    });
    $("btnRunDiff").addEventListener("click", runDiffNow);
    $("btnCopyDiff").addEventListener("click", function () {
      if (!S.diffData) { toast("请先对比两版工程", "warn"); return; }
      var raw = S.diffFile === "pins" ? (S.diffData.header_patch || "") : (S.diffData.bom_patch || "");
      if (!raw) { toast("当前补丁为空，无需复制", "warn"); return; }
      copyText(raw, "已复制 " + (S.diffFile === "pins" ? "board_pins.patch" : "bom.patch"));
    });
    $("btnDlDiff").addEventListener("click", function () {
      if (!S.diffData) { toast("请先对比两版工程", "warn"); return; }
      var raw = S.diffFile === "pins" ? (S.diffData.header_patch || "") : (S.diffData.bom_patch || "");
      if (!raw) { toast("当前补丁为空，无需下载", "warn"); return; }
      downloadText(S.diffFile === "pins" ? "board_pins.patch" : "bom.patch", raw);
    });
    $("btnHlAll").addEventListener("click", function () {
      S.hlAll = !S.hlAll; S.hlPart = null;
      this.textContent = S.hlAll ? "取消高亮" : "画布高亮改动";
      renderDiffPage();
    });
    $("chgList").addEventListener("click", function (e) {
      var row = e.target.closest("[data-chg]");
      if (!row) return;
      S.hlAll = false;
      S.hlPart = row.getAttribute("data-ref");
      S.hlTone = row.getAttribute("data-tone") || "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      renderDiffPage();
      var eda = S.status && S.status.eda;
      if (!S.syncing && eda && eda.cli_found && S.v2Path && S.hlPart) {
        syncToEda({ components: [S.hlPart] }, S.v2Path, { silentOffline: true });
      }
    });
    $("diffCanvas").addEventListener("click", function (e) {
      if (e.target.closest("#cvDiffReset")) animateViewBox("cvSvgDiff", DEFAULT_VB, "cvDiffReset");
    });
    $("diffSeg").addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      S.diffFile = b.getAttribute("data-file");
      Array.prototype.forEach.call(this.querySelectorAll("button"), function (x) {
        x.classList.toggle("active", x.getAttribute("data-file") === S.diffFile);
      });
      renderDiffPage();
    });

    // 图面体检
    $("laySeg").addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      S.layKind = b.getAttribute("data-kind");
      Array.prototype.forEach.call(this.querySelectorAll("button"), function (x) {
        x.classList.toggle("active", x.getAttribute("data-kind") === S.layKind);
      });
      refreshLayoutCheck();
    });
    $("laySwitch").addEventListener("click", function () {
      S.layOn = !S.layOn;
      this.classList.toggle("on", S.layOn);
      if (S.layOn) refreshLayoutCheck();
      else renderLayoutPage();
    });
    $("layBox").addEventListener("click", function (e) {
      var shot = e.target.closest("[data-shot]");
      if (shot) {
        var id = shot.getAttribute("data-shot");
        S.layOpen[id] = !S.layOpen[id];
        renderLayoutPage();
        return;
      }
      var loc = e.target.closest("[data-croplocate]");
      if (loc) {
        var ref = loc.getAttribute("data-croplocate");
        var kind = loc.getAttribute("data-croptype") || "component";
        if (!ref) { toast("该项暂无特定位号，已记录视口位置"); return; }
        var targets = (kind === "net") ? { nets: [ref] } : { components: [ref] };
        syncToEda(targets, S.projectPath, {});
      }
    });

    // 模型设置
    $("cfgList").addEventListener("change", function (e) {
      var pick = e.target.closest("[data-model-pick]");
      if (!pick) return;
      var id = pick.getAttribute("data-model-pick");
      var chosenModel = pick.value;
      Api.mutateModels({ action: "set_active", id: id, model: chosenModel }).then(function (st) {
        S.modelsState = st; renderModelsPage(); renderTop(); renderCodePage();
        toast("已切换当前生效模型为 " + chosenModel);
      }).catch(function (err) {
        toast(err.message || "切换模型失败", "bad");
      });
    });
    $("cfgList").addEventListener("click", function (e) {
      var ts = e.target.closest("[data-test]");
      if (ts) {
        var tid = ts.getAttribute("data-test");
        ts.disabled = true;
        ts.textContent = "测试中…";
        Api.mutateModels({ action: "test", id: tid }).then(function (res) {
          toast(res.message || (res.ok ? "连接成功" : "连接测试失败"), res.ok ? undefined : "bad");
        }).catch(function (err) {
          toast(err.message || "连接测试失败", "bad");
        }).finally(function () {
          ts.disabled = false;
          ts.textContent = "测试连接";
        });
        return;
      }
      var us = e.target.closest("[data-use]");
      if (us) {
        Api.mutateModels({ action: "set_active", id: us.getAttribute("data-use") }).then(function (st) {
          S.modelsState = st; renderModelsPage(); renderTop(); renderCodePage();
          toast("已切换当前生效模型");
        });
        return;
      }
      var dl = e.target.closest("[data-del]");
      if (dl) {
        Api.mutateModels({ action: "delete", id: dl.getAttribute("data-del") }).then(function (st) {
          S.modelsState = st; renderModelsPage(); renderTop(); renderCodePage();
          toast("已从本机删除模型配置");
        });
        return;
      }
      var ed = e.target.closest("[data-edit]");
      if (ed) {
        var id = ed.getAttribute("data-edit");
        var m = (S.modelsState.configured || []).find(function (x) { return x.id === id; });
        if (!m) return;
        S.editing = m.id;
        $("formTitle").textContent = "编辑 " + m.name;
        $("cancelEdit").classList.remove("hidden");
        S.formModels = (m.models || []).slice();
        $("advRetry").value = m.retry || "default";
        if (m.kind === "custom") {
          $("cId").value = m.preset || "";
          $("cName").value = m.name || "";
          $("cBase").value = m.base_url || "";
          $("cProto").value = m.protocol || "openai";
          $("cKey").value = "";
          setFormMode("custom");
        } else {
          $("pProvider").value = m.preset;
          $("pKey").value = "";
          $("pKeyHint").textContent = "已保存过密钥，留空即保留原密钥。";
          $("advBase").value = m.base_url || "";
          setFormMode("preset");
        }
        updateSubQuickButtons();
        renderModelCatalog();
        renderModelsPage();
        $("formCard").scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      if (e.target.closest("select, button, option")) return;
      var row = e.target.closest(".mrow[data-mid]");
      if (!row) return;
      var mid = row.getAttribute("data-mid");
      var curActId = S.modelsState && S.modelsState.active && S.modelsState.active.id;
      if (mid && mid !== curActId) {
        Api.mutateModels({ action: "set_active", id: mid }).then(function (st) {
          S.modelsState = st; renderModelsPage(); renderTop(); renderCodePage();
          toast("已切换当前生效模型");
        }).catch(function (err) {
          toast(err.message || "切换模型失败", "bad");
        });
      }
    });

    $("btnCopyAppDir").addEventListener("click", function () {
      var dirText = ($("appDirPath").textContent || "").trim();
      if (!dirText || dirText === "未获取到程序目录") {
        toast("尚未获取到程序位置", "warn");
        return;
      }
      var btn = $("btnCopyAppDir");
      copyText(dirText, "已复制程序所在位置", function () {
        btn.textContent = "✓ 已复制";
        setTimeout(function () { btn.textContent = "一键复制程序位置"; }, 1500);
      });
    });

    $("btnOpenAppDir").addEventListener("click", function () {
      var btn = $("btnOpenAppDir");
      if (btn.disabled) return;
      btn.disabled = true;
      Api.openAppDir().then(function (res) {
        toast(res.message || "已打开程序文件夹");
      }).catch(function (err) {
        toast(err.message || "打开程序文件夹失败", "bad");
      }).finally(function () {
        btn.disabled = false;
      });
    });

    $("cancelEdit").addEventListener("click", function () { resetModelForm(); renderModelsPage(); });
    $("formSeg").addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (b) { setFormMode(b.getAttribute("data-form")); checkFormMismatch(); }
    });
    $("pProvider").addEventListener("change", function () {
      var p = presetMeta(this.value);
      $("advBase").value = "";
      $("advBase").placeholder = p ? p.base_url : "";
      updateSubQuickButtons();
      checkFormMismatch();
    });
    $("pTipBtn").addEventListener("click", function () { $("pTip").classList.toggle("hidden"); });
    function bindKeyEye(btnId, inpId) {
      $(btnId).addEventListener("click", function () {
        var inp = $(inpId);
        var show = inp.type === "password";
        inp.type = show ? "text" : "password";
        this.textContent = show ? "隐藏" : "显示";
        this.setAttribute("aria-pressed", show ? "true" : "false");
      });
    }
    bindKeyEye("pKeyEye", "pKey");
    bindKeyEye("cKeyEye", "cKey");
    $("pKey").addEventListener("input", checkFormMismatch);
    $("advBase").addEventListener("input", checkFormMismatch);
    $("cBase").addEventListener("input", checkFormMismatch);
    $("cKey").addEventListener("input", checkFormMismatch);
    $("cProto").addEventListener("change", checkFormMismatch);
    $("advToggle").addEventListener("click", function () { S.advOpen = !S.advOpen; syncAdv(); });

    $("subQuickWrap").addEventListener("click", function (e) {
      var b = e.target.closest("[data-sub-url]");
      if (!b) return;
      $("advBase").value = b.getAttribute("data-sub-url");
      if (!S.advOpen) { S.advOpen = true; syncAdv(); }
      checkFormMismatch();
    });

    $("btnAddModel").addEventListener("click", function () {
      var p = presetMeta($("pProvider").value);
      S.formModels.push((S.form === "preset" && p ? p.default_model : "custom-model"));
      renderModelCatalog();
    });
    $("modelList").addEventListener("input", function (e) {
      var inp = e.target.closest("[data-minput]");
      if (inp) S.formModels[parseInt(inp.getAttribute("data-minput"), 10)] = inp.value;
    });
    $("modelList").addEventListener("click", function (e) {
      var d = e.target.closest("[data-mdel]");
      if (d) { S.formModels.splice(parseInt(d.getAttribute("data-mdel"), 10), 1); renderModelCatalog(); }
    });

    $("btnCancel").addEventListener("click", function () { resetModelForm(); renderModelsPage(); });
    $("btnSave").addEventListener("click", function () {
      var payload = {
        action: "save",
        id: S.editing || "",
        kind: S.form,
        retry: $("advRetry").value,
        models: S.formModels.slice()
      };
      if (S.form === "preset") {
        payload.preset = $("pProvider").value;
        payload.api_key = $("pKey").value.trim();
        payload.base_url = $("advBase").value.trim();
      } else {
        payload.custom_id = $("cId").value.trim();
        payload.name = $("cName").value.trim();
        payload.base_url = $("cBase").value.trim();
        payload.protocol = $("cProto").value;
        payload.api_key = $("cKey").value.trim();
      }
      Api.mutateModels(payload).then(function (res) {
        if (res.blocked_by_mismatch) {
          toast(res.error || "订阅密钥与按量地址错配，已阻止保存", "bad");
          checkFormMismatch();
          return;
        }
        S.modelsState = res;
        resetModelForm();
        renderModelsPage();
        renderTop();
        renderCodePage();
        toast("已保存模型配置到本机");
      }).catch(function (err) {
        if (S.form === "custom") $("cIdErr").textContent = err.message;
        toast(err.message || "保存失败", "bad");
      });
    });

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        $("projMenu").classList.remove("open");
        closePathModal();
      }
    });
  }

  /* =========================================================
   * 13. 启动入口
   * ========================================================= */
  function init() {
    var savedTheme = null;
    try { savedTheme = localStorage.getItem("pb-theme"); } catch (e) {}
    var qp = new URLSearchParams(window.location.search || "");
    var qTheme = qp.get("theme");
    applyTheme((qTheme === "dark" || qTheme === "light") ? qTheme : (savedTheme === "dark" ? "dark" : "light"), false);

    bindEvents();

    Promise.all([Api.getStatus(), Api.getModels()]).then(function (pair) {
      var st = pair[0], ms = pair[1];
      S.status = st;
      S.examples = st.examples || [];
      S.recentProjects = st.recent_projects || [];
      S.modelsState = ms;
      renderModelsPage();
      resetModelForm();
      renderTop();
      renderCompilerHint();
      renderDiffSelectors();

      var initPath = qp.get("project");
      if (!initPath) {
        initPath = (S.recentProjects[0] && S.recentProjects[0].path) || (S.examples[0] && S.examples[0].path) || "";
      }
      return loadProject(initPath, null);
    }).then(function () {
      var hash = (window.location.hash || "").replace(/^#/, "");
      if (hash === "trace") {
        S.file = "trace";
        goPage("code");
        renderCodePage();
      } else if (/^(check|code|diff|layout|model)$/.test(hash)) {
        goPage(hash);
      }
    }).catch(function (err) {
      toast(err.message || "连接本地后端失败", "bad");
    });
  }

  init();
})();
