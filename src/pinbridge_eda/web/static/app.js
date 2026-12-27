(function () {
  "use strict";

  /* =========================================================
   * 1. API 请求层（纯标准 fetch，零 Mock 假数据）
   * ========================================================= */
  var Api = {
    request: function (url, method, body, signal) {
      var opts = {
        method: method || "GET",
        headers: { "Accept": "application/json" }
      };
      if (body !== undefined) {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
      }
      if (signal) {
        opts.signal = signal;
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
    getStatus: function (probe) { return Api.request(probe ? "/api/status?probe=1" : "/api/status", "GET"); },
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
    generate: function (projectPath, mcu, allowWarnings, useLlm, llmTargets, signal) {
      var body = {
        project_path: projectPath,
        mcu_designator: mcu || null,
        allow_warnings: !!allowWarnings,
        use_llm: !!useLlm,
        hal_target: S.halTarget || "generic"
      };
      if (Array.isArray(llmTargets) && llmTargets.length) {
        body.llm_targets = llmTargets;
      }
      return Api.request("/api/generate", "POST", body, signal);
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
    advancedFeature: function (projectPath, featureId, mcu, signal) {
      return Api.request("/api/advanced-feature", "POST", {
        project_path: projectPath,
        feature_id: featureId,
        mcu_designator: mcu || null
      }, signal);
    },
    mutateModels: function (payload) {
      return Api.request("/api/models", "POST", payload);
    },
    discoverModels: function (payload) {
      return Api.request("/api/models/discover", "POST", payload);
    },
    exportZip: function (payload) {
      return fetch("/api/export-zip", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {})
      }).then(function (resp) {
        if (!resp.ok) {
          return resp.text().then(function (txt) {
            var data = {};
            try { data = txt ? JSON.parse(txt) : {}; } catch (e) {}
            throw new Error(data.error || ("打包下载失败 (HTTP " + resp.status + ")"));
          });
        }
        return resp.blob();
      });
    },
    openAppDir: function () {
      return Api.request("/api/open-app-dir", "POST", {});
    },
    savePinOverrides: function (projectPath, entries, reset, mcu) {
      return Api.request("/api/pin-overrides", "POST", {
        project_path: projectPath,
        entries: entries || [],
        reset: !!reset,
        mcu_designator: mcu || null
      });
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
    llmGenerateData: null,
    configVersion: "",
    llmConfigVersion: "",
    fileViewMode: { pins: "local", bringup: "local", report: "local", trace: "local" },
    locatePart: null,
    locateId: null,
    lastCheck: "--:--:--",
    loadSeq: 0, checkSeq: 0, statusSeq: 0, diffSeq: 0, layoutSeq: 0,
    projectLoading: false,
    checkDone: false,
    running: false,
    ranOnce: false,
    syncing: false,
    syncTimerId: null,
    file: "pins",
    traceMode: "timeline",
    advPanelOpen: false,
    advTasks: {},
    advTickTimerId: null,
    advCache: {},
    singleMenuOpen: false,
    packMenuOpen: false,
    packSelectedMap: {},
    llmMenuOpen: false,
    llmSelectedMap: { pins: true, bringup: true, report: true },
    llmGeneratedKeys: {},
    compilerHintDismissed: false,
    v1Path: "",
    v2Path: "",
    diffData: null,
    diffFile: "pins",
    hlPart: null,
    hlTone: null,
    hlAll: false,
    layKind: "sch",
    pcbPanelOpen: true,
    pinoutPreviewOpen: true,
    pinoutSelectedPin: null,
    pinReviewOpen: false,
    pinReviewFilter: "pending",
    pinReviewDraft: {},
    halTarget: "generic",
    halSeq: 0,
    overrideGenSeq: 0,
    halSwitching: false,
    pcbViewMode: "overview",
    pcbSelectedIssueIdx: null,
    pcbZoom: 1,
    layOn: true,
    layData: null,
    layOpen: {},
    llmRunning: false,
    llmAbortCtrl: null,
    llmStartAt: 0,
    llmTimerId: null,
    llmLastDuration: null,
    llmStatusText: "",
    llmStatusKind: "",
    picking: false,
    pickTarget: "main",
    customDiffProjects: [],
    lastStatusPoll: 0,
    modelsState: { active: null, configured: [], presets: [], subscription_endpoints: {} },
    form: "preset",
    editing: null,
    advOpen: false,
    formModels: [],
    formSelectedModel: "",
    discoverModels: [],
    discoverOpen: false,
    discoverLoading: false,
    discoverQuery: "",
    discoverSource: "",
    discoverMessage: "",
    customModelOpen: false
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
      try {
        if (document.execCommand("copy")) done();
        else toast("浏览器拦截了剪贴板访问，请手动复制", "warn");
      }
      catch (e) { toast("浏览器拦截了剪贴板访问，请手动复制", "warn"); }
      document.body.removeChild(ta);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, fallback);
    } else {
      fallback();
    }
  }

  function downloadBlob(name, blob) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url; a.download = name;
    document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(url); if (a.parentNode) a.parentNode.removeChild(a); }, 300);
  }

  function downloadText(name, text) {
    downloadBlob(name, new Blob([text], { type: "text/plain;charset=utf-8" }));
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

  function projectDisplayName(ana) {
    var example = (S.examples || []).find(function (ex) { return ex.path === ana.project_root; });
    return (example && example.name) || ana.project_name || "未命名工程";
  }

  function renderTop() {
    var ana = S.analyzeData && S.analyzeData.analysis;
    var incomplete = isIncompleteProject();
    var projName = ana ? projectDisplayName(ana) : (S.projectPath ? S.projectPath.split(/[\\/]/).pop() : "选择工程");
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
      runBtn.disabled = S.projectLoading || incomplete || !S.projectPath;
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
      '<span class="t">打开本地 .eprj3 / .epro2 工程…</span>' +
      '<span class="s">支持 .eprj3 目录或网页另存的 .epro2 文件（本地只读解析）</span>' +
      "</span></button>";

    $("projMenu").innerHTML = html;
  }

  /* =========================================================
   * 5. 真实坐标交互式 SVG 画布与动画引擎
   * ========================================================= */
  function clampNum(v, lo, hi) {
    return v < lo ? lo : (v > hi ? hi : v);
  }

  function anchorOnBox(box, tx, ty) {
    var x1 = box.x, y1 = box.y, x2 = box.x + box.w, y2 = box.y + box.h;
    var padX = Math.min(6, box.w * 0.2);
    var padY = Math.min(4, box.h * 0.2);
    if (tx < x1) return { x: x1, y: +clampNum(ty, y1 + padY, y2 - padY).toFixed(1), side: "L" };
    if (tx > x2) return { x: x2, y: +clampNum(ty, y1 + padY, y2 - padY).toFixed(1), side: "R" };
    if (ty < y1) return { x: +clampNum(tx, x1 + padX, x2 - padX).toFixed(1), y: y1, side: "T" };
    if (ty > y2) return { x: +clampNum(tx, x1 + padX, x2 - padX).toFixed(1), y: y2, side: "B" };
    var dL = Math.abs(tx - x1), dR = Math.abs(x2 - tx), dT = Math.abs(ty - y1), dB = Math.abs(y2 - ty);
    var m = Math.min(dL, dR, dT, dB);
    if (m === dL) return { x: x1, y: +clampNum(ty, y1 + padY, y2 - padY).toFixed(1), side: "L" };
    if (m === dR) return { x: x2, y: +clampNum(ty, y1 + padY, y2 - padY).toFixed(1), side: "R" };
    if (m === dT) return { x: +clampNum(tx, x1 + padX, x2 - padX).toFixed(1), y: y1, side: "T" };
    return { x: +clampNum(tx, x1 + padX, x2 - padX).toFixed(1), y: y2, side: "B" };
  }

  function facingAnchors(b1, b2, fyHint, tyHint) {
    var cx1 = b1.x + b1.w / 2, cy1 = b1.y + b1.h / 2;
    var cx2 = b2.x + b2.w / 2, cy2 = b2.y + b2.h / 2;
    var padY1 = Math.min(6, b1.h * 0.22), padY2 = Math.min(6, b2.h * 0.22);
    var padX1 = Math.min(8, b1.w * 0.22), padX2 = Math.min(8, b2.w * 0.22);
    if (b2.x > b1.x + b1.w + 4) {
      return {
        axis: "H",
        a1: { x: +(b1.x + b1.w).toFixed(1), y: +clampNum(fyHint !== null ? fyHint : cy1, b1.y + padY1, b1.y + b1.h - padY1).toFixed(1) },
        a2: { x: +b2.x.toFixed(1), y: +clampNum(tyHint !== null ? tyHint : cy2, b2.y + padY2, b2.y + b2.h - padY2).toFixed(1) }
      };
    }
    if (b1.x > b2.x + b2.w + 4) {
      return {
        axis: "H",
        a1: { x: +b1.x.toFixed(1), y: +clampNum(fyHint !== null ? fyHint : cy1, b1.y + padY1, b1.y + b1.h - padY1).toFixed(1) },
        a2: { x: +(b2.x + b2.w).toFixed(1), y: +clampNum(tyHint !== null ? tyHint : cy2, b2.y + padY2, b2.y + b2.h - padY2).toFixed(1) }
      };
    }
    if (cy2 >= cy1) {
      return {
        axis: "V",
        a1: { x: +clampNum(cx1, b1.x + padX1, b1.x + b1.w - padX1).toFixed(1), y: +(b1.y + b1.h).toFixed(1) },
        a2: { x: +clampNum(cx2, b2.x + padX2, b2.x + b2.w - padX2).toFixed(1), y: +b2.y.toFixed(1) }
      };
    }
    return {
      axis: "V",
      a1: { x: +clampNum(cx1, b1.x + padX1, b1.x + b1.w - padX1).toFixed(1), y: +b1.y.toFixed(1) },
      a2: { x: +clampNum(cx2, b2.x + padX2, b2.x + b2.w - padX2).toFixed(1), y: +(b2.y + b2.h).toFixed(1) }
    };
  }

  function buildBoardGeometry(preview, tones) {
    tones = tones || {};
    var comps = (preview && preview.components) || [];
    var wires = (preview && preview.wires) || [];
    var netLinks = (preview && preview.net_links) || [];
    var bounds = (preview && preview.bounds) || { min_x: 0, max_x: 100, min_y: 0, max_y: 100 };
    var isDense = comps.length > 24;
    var isMidSmall = comps.length > 10 && comps.length <= 24;

    var minX = bounds.min_x, maxX = bounds.max_x;
    var minY = bounds.min_y, maxY = bounds.max_y;
    var spanX = Math.max(20, maxX - minX);
    var spanY = Math.max(20, maxY - minY);

    var padL = isMidSmall ? 36 : 42;
    var padR = isMidSmall ? 36 : 42;
    var padT = isMidSmall ? 20 : 30;
    var padB = isMidSmall ? 26 : 34;
    var drawW = 560 - padL - padR;
    var drawH = 220 - padT - padB;
    var scaleY = Math.min(drawW / spanX, drawH / spanY);
    var scaleX = isMidSmall ? Math.min(drawW / spanX, (drawH / spanY) * 1.85) : scaleY;
    if (isMidSmall) scaleY = drawH / spanY;
    var offX = padL + (drawW - spanX * scaleX) / 2;
    var offY = padT + (drawH - spanY * scaleY) / 2;

    function mapX(x) { return +(offX + (x - minX) * scaleX).toFixed(1); }
    function mapY(y) { return +(offY + (maxY - y) * scaleY).toFixed(1); }

    var midBoxW = 28, midBoxH = 13.5;
    if (isMidSmall) {
      var nonMcuPts = comps.filter(function (c) { return !c.is_mcu && c.designator; }).map(function (c) {
        return { x: mapX(c.x), y: mapY(c.y) };
      });
      var minDx = 999, minDy = 999;
      for (var i = 0; i < nonMcuPts.length; i++) {
        for (var j = i + 1; j < nonMcuPts.length; j++) {
          var dx = Math.abs(nonMcuPts[i].x - nonMcuPts[j].x);
          var dy = Math.abs(nonMcuPts[i].y - nonMcuPts[j].y);
          if (dy < 12 && dx > 1 && dx < minDx) minDx = dx;
          if (dx < 24 && dy > 1 && dy < minDy) minDy = dy;
        }
      }
      midBoxW = +clampNum(Math.min(28, minDx - 4), 22, 28).toFixed(1);
      midBoxH = +clampNum(Math.min(13.5, minDy - 2.6), 11, 13.5).toFixed(1);
    }

    var boxes = {};
    var compNodes = [];
    comps.forEach(function (c) {
      var des = c.designator;
      if (!des) return;
      var cx = mapX(c.x);
      var cy = mapY(c.y);
      var w = c.is_mcu ? 72 : 34;
      var h = c.is_mcu ? 44 : 20;

      if (isMidSmall) {
        if (c.is_mcu && c.pin_bounds) {
          var mpb = c.pin_bounds;
          var mpx1 = mapX(mpb.min_x), mpx2 = mapX(mpb.max_x);
          var mpy1 = mapY(mpb.max_y), mpy2 = mapY(mpb.min_y);
          var mPinW = Math.max(0, mpx2 - mpx1);
          var mPinH = Math.max(0, mpy2 - mpy1);
          w = Math.round(clampNum(mPinW > 24 ? mPinW - 14 : 52, 46, 62));
          h = Math.round(clampNum(mPinH - 10, 56, 118));
          cx = +((mpx1 + mpx2) / 2).toFixed(1);
          cy = +((mpy1 + mpy2) / 2).toFixed(1);
        } else if (c.is_mcu) {
          w = 54;
          h = 56;
        } else {
          w = midBoxW;
          h = midBoxH;
        }
      } else if (!isDense && c.pin_bounds) {
        var pb = c.pin_bounds;
        var px1 = mapX(pb.min_x), px2 = mapX(pb.max_x);
        var py1 = mapY(pb.max_y), py2 = mapY(pb.min_y);
        var pinW = Math.max(0, px2 - px1);
        var pinH = Math.max(0, py2 - py1);
        var pcx = (px1 + px2) / 2;
        var pcy = (py1 + py2) / 2;
        if (c.is_mcu) {
          w = Math.round(clampNum(pinW > 30 ? pinW - 22 : 84, 76, 104));
          h = Math.round(clampNum(pinH + 18, 52, 94));
          cx = +pcx.toFixed(1);
          cy = +pcy.toFixed(1);
        } else {
          w = Math.round(clampNum(des.length * 7 + 12, 40, 54));
          h = Math.round(clampNum(pinH > 12 ? pinH + 14 : 22, 22, 54));
          if (pinH > 0) cy = +pcy.toFixed(1);
        }
      }

      var x = +clampNum(cx - w / 2, 18, 542 - w).toFixed(1);
      var y = +clampNum(cy - h / 2, 16, 194 - h).toFixed(1);
      boxes[des] = { x: x, y: y, w: w, h: h };
      compNodes.push({ c: c, x: x, y: y, w: w, h: h, compact: isMidSmall });
    });

    var pinDots = [];
    var wirePaths = wires.slice(0, 260).map(function (w) {
      var wx1 = mapX(w.x1), wy1 = mapY(w.y1);
      var wx2 = mapX(w.x2), wy2 = mapY(w.y2);
      var fromPart = w.from_part || "";
      var toPart = w.to_part || "";
      var hasBothEnds = !!(fromPart && toPart && fromPart !== toPart);
      var isStub = isMidSmall && !hasBothEnds;
      var pts = [[wx1, wy1], [wx2, wy2]];
      if (!isDense) {
        if (fromPart && boxes[fromPart]) {
          var a1 = anchorOnBox(boxes[fromPart], wx1, wy1);
          if (Math.abs(a1.x - wx1) > 0.6 || Math.abs(a1.y - wy1) > 0.6) {
            pts.unshift([a1.x, a1.y]);
          }
          if (!isStub) pinDots.push({ x: a1.x, y: a1.y, parts: [fromPart, toPart], net: false, compact: isMidSmall });
        }
        if (toPart && boxes[toPart]) {
          var a2 = anchorOnBox(boxes[toPart], wx2, wy2);
          if (Math.abs(a2.x - wx2) > 0.6 || Math.abs(a2.y - wy2) > 0.6) {
            pts.push([a2.x, a2.y]);
          }
          if (!isStub) pinDots.push({ x: a2.x, y: a2.y, parts: [fromPart, toPart], net: false, compact: isMidSmall });
        }
      }
      return {
        pts: pts,
        fromPart: fromPart,
        toPart: toPart,
        isPower: !!w.is_power,
        isNetLink: false,
        isStub: isStub,
        dense: isDense
      };
    });

    var netPaths = [];
    if (!isDense && netLinks.length) {
      var pairCount = {};
      netLinks.slice(0, 48).forEach(function (lk) {
        var b1 = boxes[lk.from_part], b2 = boxes[lk.to_part];
        if (!b1 || !b2) return;
        var pk = [lk.from_part, lk.to_part].sort().join("|");
        var idx = pairCount[pk] || 0;
        pairCount[pk] = idx + 1;
        var fyHint = lk.from_y !== undefined ? mapY(lk.from_y) : null;
        var tyHint = lk.to_y !== undefined ? mapY(lk.to_y) : null;
        var fa = facingAnchors(b1, b2, fyHint, tyHint);
        var pts;
        if (fa.axis === "H") {
          var frac = clampNum(0.38 + (idx % 4) * 0.12, 0.25, 0.78);
          var midX = +(fa.a1.x + (fa.a2.x - fa.a1.x) * frac).toFixed(1);
          pts = [[fa.a1.x, fa.a1.y], [midX, fa.a1.y], [midX, fa.a2.y], [fa.a2.x, fa.a2.y]];
        } else {
          var fracY = clampNum(0.38 + (idx % 4) * 0.12, 0.25, 0.78);
          var midY = +(fa.a1.y + (fa.a2.y - fa.a1.y) * fracY).toFixed(1);
          pts = [[fa.a1.x, fa.a1.y], [fa.a1.x, midY], [fa.a2.x, midY], [fa.a2.x, fa.a2.y]];
        }
        pinDots.push({ x: fa.a1.x, y: fa.a1.y, parts: [lk.from_part, lk.to_part], net: true, compact: isMidSmall });
        pinDots.push({ x: fa.a2.x, y: fa.a2.y, parts: [lk.from_part, lk.to_part], net: true, compact: isMidSmall });
        netPaths.push({
          pts: pts,
          fromPart: lk.from_part,
          toPart: lk.to_part,
          isPower: !!lk.is_power,
          isNetLink: true,
          isStub: false,
          dense: false
        });
      });
    }

    return { boxes: boxes, compNodes: compNodes, wirePaths: wirePaths, netPaths: netPaths, pinDots: pinDots };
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

  function renderBoardSvg(preview, tones, caption, svgId, focusPart, neutralMcu) {
    var geom = buildBoardGeometry(preview, tones);
    LAYOUT_CACHE[svgId] = geom.boxes;
    var curVb = (VB_STATE[svgId] || DEFAULT_VB).map(function (n) { return n.toFixed(2); }).join(" ");
    var focusTone = focusPart ? (tones[focusPart] || "warn") : "";

    function wireHtml(w) {
      var isHl = !!(focusPart && (w.fromPart === focusPart || w.toPart === focusPart));
      var cls = "cv-wire" +
        (w.dense ? " dense" : "") +
        (w.isStub ? " stub" : "") +
        (w.isNetLink ? " cv-wire-net" : "") +
        (w.isPower ? " power" : "") +
        (isHl ? " hl " + focusTone : "");
      var ptsStr = w.pts.map(function (p) { return p[0] + "," + p[1]; }).join(" ");
      return '<polyline class="' + cls + '" points="' + ptsStr + '"/>';
    }

    var netWiresHtml = geom.netPaths.map(wireHtml).join("");
    var wiresHtml = geom.wirePaths.map(wireHtml).join("");

    var dotsHtml = "";
    if (geom.pinDots.length) {
      var seenDot = {};
      dotsHtml = geom.pinDots.map(function (d) {
        var key = d.x + "," + d.y + "," + (d.net ? "n" : "w");
        if (seenDot[key]) return "";
        seenDot[key] = true;
        var isHl = !!(focusPart && d.parts.indexOf(focusPart) >= 0);
        var cls = "cv-pin-dot" + (d.net ? " net" : "") + (isHl ? " hl " + focusTone : "");
        var r = isHl ? (d.compact ? "1.8" : "2.4") : (d.compact ? "1.3" : "1.9");
        return '<circle class="' + cls + '" cx="' + d.x + '" cy="' + d.y + '" r="' + r + '"/>';
      }).join("");
    }

    var partsHtml = geom.compNodes.map(function (item) {
      var c = item.c;
      var t = tones[c.designator];
      if (!t && c.is_mcu && !neutralMcu) t = "ok";
      var pCls = "cv-part" + (t ? " hl " + t : "");
      var tCls = "cv-t" + (item.compact && !c.is_mcu ? " sm" : "") + (t ? " hl " + t : "");
      return '<g class="cv-node" data-part="' + esc(c.designator) + '">' +
        '<rect class="' + pCls + '" x="' + item.x + '" y="' + item.y + '" width="' + item.w + '" height="' + item.h + '" rx="' + (item.compact && !c.is_mcu ? "3.5" : "5") + '"/>' +
        '<text class="' + tCls + '" x="' + (item.x + item.w / 2) + '" y="' + (item.y + item.h / 2 + (c.is_mcu ? -2 : (item.compact ? 2.5 : 3))) + '">' + esc(c.designator) + "</text>" +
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
      holes + netWiresHtml + wiresHtml + partsHtml + dotsHtml + fx +
      '<text class="cv-s" x="280" y="207">' + esc(caption) + "</text>" +
      "</svg>";
  }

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
      copyText(rb.prompt_markdown, "画板返工单已复制", function () {
        if (btn.onclick !== copyBrief) return;
        label.textContent = "已复制 ✓";
        setTimeout(function () {
          if (btn.onclick === copyBrief) label.textContent = "复制画板返工单";
        }, 1600);
      });
    };
  }

  function renderCheckPage() {
    var incomplete = isIncompleteProject();
    $("p-check").classList.toggle("orphan-mode", incomplete);
    $("orphanCard").classList.toggle("hidden", !incomplete);
    renderPinoutPreviewPanel();

    var data = S.analyzeData;
    var ana = data && data.analysis;
    renderRepairBrief(data && data.repair_brief);

    if (!ana) {
      $("heroDetails").innerHTML = '<div class="hero-line"><b class="hero-name">尚未加载工程</b></div>';
      $("heroChips").innerHTML = '<span class="chip">请从左上角下拉选择公开样例或打开本地工程</span>';
      $("heroKpis").innerHTML = '<div class="kpi"><b>—</b><span>器件</span></div><div class="kpi"><b>—</b><span>网络</span></div><div class="kpi"><b>—</b><span>层板</span></div>';
      $("diagList").innerHTML = '<div class="empty"><b>还没有可诊断的内容</b>选择一个工程后将自动读取原理图网表并执行体检。</div>';
      $("canvasBox").innerHTML = '<div class="empty" style="border:0;background:transparent"><b>暂无坐标数据</b></div>';
      $("canvasTip").textContent = "";
      updateSyncButton();
      $("savingCard").innerHTML = "";
      renderPinReviewPanel();
      return;
    }

    if (incomplete) {
      renderIncompleteGuide(ana);
      renderPinReviewPanel();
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

    $("heroDetails").innerHTML =
      '<div class="hero-line"><b class="hero-name">' + esc(projectDisplayName(ana)) + "</b>" +
        mcuLine +
        '<button class="btn ok sm" id="btnMcu" type="button">换主控</button>' +
      "</div>" + editRow;
    $("heroChips").innerHTML = vChip + cChip + iChip + pcbChip + l4Badge(gen);
    $("heroKpis").innerHTML =
      '<div class="kpi"><b>' + ana.component_count + "</b><span>器件</span></div>" +
      '<div class="kpi"><b>' + ana.net_count + "</b><span>网络</span></div>" +
      '<div class="kpi"><b>' + (ana.pcb_layers !== null && ana.pcb_layers !== undefined ? ana.pcb_layers : "—") + "</b><span>层板</span></div>";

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
          pcbMismatchNotice(it, ana.pcb_consistency) +
          '<p class="fix"><b>怎么改</b>' + esc(it.fix) + "</p>" +
          '<div class="diag-foot"><span class="mono">' + esc(it.meta) + "</span>" +
            (it.target_part ? '<button class="btn ghost sm" data-locate="' + esc(it.id) + '" data-part="' + esc(it.target_part) + '" type="button">定位</button>' : "") +
          "</div></article>";
      }).join("");
    }

    // 3. 右栏真实坐标画布定位预览
    renderCheckCanvasArea();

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

    renderPinReviewPanel();
  }

  function renderPinoutPreviewPanel() {
    var panel = $("pinoutPreviewPanel");
    if (!panel) return;
    var data = S.analyzeData;
    var preview = data && data.pinout_preview;
    var stage = $("pinoutPreviewStage"), detail = $("pinoutPreviewDetail");
    var hidden = !data || !data.analysis || isIncompleteProject();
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
        updateCheckLocateVisuals();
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
    if (!S.analyzeData || isIncompleteProject() || !rows.length) {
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

    $("orphanOpen").onclick = openPathModal;
    if ($("orphanFallback")) {
      $("orphanFallback").onclick = function () {
        loadProject(S.examples[0].path);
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
      var avail = getEdaSyncAvailability();
      var suffix = avail.canAutoSync ? "" : "（工作台画布预览）";
      $("canvasTip").textContent = "已定位：" + S.locatePart + (curCard ? " · " + curCard.title : " · 器件高亮") + suffix;
    } else {
      $("canvasTip").textContent = cards.length
        ? "点左边诊断的「定位」，或点击画布中的异常器件，即可在预览中聚焦。"
        : "当前工程未发现电路异常，无需定位或高亮故障器件。";
    }
    var preview = ana.layout_preview || { components: [], wires: [], bounds: {} };
    if (!(preview.components || []).length) {
      $("canvasBox").innerHTML = '<div class="empty" style="border:0;background:transparent"><b>暂无可绘制器件坐标</b></div>';
    } else {
      $("canvasBox").innerHTML = renderBoardSvg(preview, tones, projectDisplayName(ana) + " · " + (mcu ? mcu.name : "无主控"), "cvSvg", focusPart) +
        '<button class="cv-reset hidden" id="cvReset" type="button">复位视图</button>';
      var focusRect = focusPart && LAYOUT_CACHE.cvSvg ? LAYOUT_CACHE.cvSvg[focusPart] : null;
      animateViewBox("cvSvg", focusRect ? focusBoxForRect(focusRect) : DEFAULT_VB, "cvReset");
    }
    updateSyncButton();
  }

  function updateCheckLocateVisuals() {
    Array.prototype.forEach.call($("diagList").querySelectorAll(".diag[data-diag]"), function (el) {
      el.classList.toggle("active", el.getAttribute("data-diag") === S.locateId);
    });
    renderCheckCanvasArea();
  }

  function updateSyncButton() {
    var btn = $("btnSync");
    if (!btn || S.syncing) return;
    var hasFindings = checkHasFindings();
    var mcuStatic = isCheckMcu(S.locatePart) && !hasFindings;
    var avail = getEdaSyncAvailability();
    var boundaryOff = !avail.canManualSync;
    var off = isIncompleteProject() || !S.locatePart || mcuStatic || boundaryOff;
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

  /* =========================================================
   * 7. 页面渲染：2. 代码与报告（4 项核心产物 + 折叠高级功能）
   * ========================================================= */
  var FILES = [
    { id: "pins", title: "引脚定义头文件", name: "board_pins.h", key: "board_pins_h", desc: "经原理图网表逐行核对的芯片引脚宏定义" },
    { id: "bringup", title: "上电自检代码", name: "bringup_test.c", key: "bringup_test_c", desc: "焊接完成后验证引脚、I2C 与 SPI 连通性的最小测试程序" },
    { id: "report", title: "工程诊断报告", name: "report.md", key: "report_md", desc: "器件总览、主控引脚映射与立创贴片库分布" },
    { id: "trace", title: "核验与编译日志", name: "verify_trace.log", key: "verify_trace_raw", desc: "安全门禁、引脚网表核对与本机 C 编译记录" }
  ];

  var HAL_FILES = [
    { id: "hal_h", title: "HAL 抽象接口", name: "pinbridge_hal.h", key: "pinbridge_hal_h", desc: "统一板级 HAL 抽象接口与 5 态返回码" },
    { id: "hal_stm32", title: "STM32 HAL 适配", name: "hal/stm32_hal.c", key: "hal_stm32_c", desc: "物理脚号到 GPIOx / GPIO_PIN_x 的显式查表适配骨架" },
    { id: "hal_stc51", title: "STC51 HAL 适配", name: "hal/stc51_hal.c", key: "hal_stc51_c", desc: "兼容 SDCC 4.5.0 C89/8051 的端口位映射、安全关断与软件 I2C 探测桩" },
    { id: "hal_esp32", title: "ESP32 HAL 骨架", name: "hal/esp32_hal.c", key: "hal_esp32_c", desc: "ESP-IDF 适配骨架（纯输入脚硬禁输出）" },
    { id: "hal_esp32_cmake", title: "ESP32 CMake 示例", name: "hal/CMakeLists.txt.esp32.example", key: "hal_esp32_cmake", desc: "ESP-IDF 组件注册示例" },
    { id: "hal_ch32", title: "CH32 HAL 骨架", name: "hal/ch32_hal.c", key: "hal_ch32_c", desc: "WCH SPL 适配骨架（自动去重端口时钟）" },
    { id: "hal_ch32_mk", title: "CH32 构建示例", name: "hal/Makefile.ch32.example", key: "hal_ch32_makefile", desc: "目标平台 riscv-none-elf-gcc L5 编译示例" },
    { id: "hal_generic", title: "通用桩与故障替身", name: "hal/generic.c", key: "hal_generic_c", desc: "支持默认未实现隔离与 I2C NACK 故障注入替身" },
    { id: "hal_mk", title: "STM32 构建示例", name: "hal/Makefile.stm32.example", key: "hal_makefile", desc: "目标平台 arm-none-eabi-gcc L5 编译示例" }
  ];

  function getActiveCoreFiles() {
    var art = (S.generateData && S.generateData.artifacts) || {};
    var extra = HAL_FILES.filter(function (hf) { return !!art[hf.key]; });
    return FILES.concat(extra);
  }

  var LLM_CORE_TARGETS = [
    { id: "pins", title: "引脚定义头文件", name: "board_pins.h", key: "board_pins_h", label: "引脚定义头文件 (board_pins.h)" },
    { id: "bringup", title: "上电自检代码", name: "bringup_test.c", key: "bringup_test_c", label: "上电自检代码 (bringup_test.c)" },
    { id: "report", title: "工程诊断报告", name: "report.md", key: "report_md", label: "工程诊断报告 (report.md)" }
  ];

  function isCheckReadyForLlm() {
    return !!(S.checkDone && !S.running && !S.projectLoading && S.projectPath && S.analyzeData && S.generateData && !isIncompleteProject());
  }

  function llmBlockReasonText() {
    if (S.running || S.projectLoading) return "正在执行一键体检，完成后可用";
    if (isIncompleteProject()) return "当前工程缺少原理图文件，无法调用模型生成";
    return "请先完成右上角「一键体检」，再调用模型生成";
  }

  function hasLlmResultForFile(fileId) {
    if (!S.llmGenerateData || !S.llmGeneratedKeys) return false;
    if (fileId === "trace") {
      return LLM_CORE_TARGETS.some(function (t) { return !!S.llmGeneratedKeys[t.id]; });
    }
    return !!S.llmGeneratedKeys[fileId];
  }

  function isFileInLlmMode(fileId) {
    var modeMap = S.fileViewMode || {};
    return !!(S.llmGenerateData && hasLlmResultForFile(fileId) && modeMap[fileId] === "llm");
  }

  function getSelectedLlmTargets() {
    return LLM_CORE_TARGETS.filter(function (t) {
      return S.llmSelectedMap[t.id] !== false;
    }).map(function (t) {
      return t.id;
    });
  }

  var ADV_FEATURES = [
    {
      id: "adv:power_safety",
      featureId: "power_safety",
      title: "上电前安全核查",
      name: "power_safety_checklist.md",
      lang: "report",
      eta: "约 2–4 分钟",
      desc: "通电前电源对地短路测量顺序、上下拉状态与调试口接线核对"
    },
    {
      id: "adv:peripheral_driver",
      featureId: "peripheral_driver",
      title: "外设驱动模板",
      name: "peripheral_drivers_template.c",
      lang: "pins",
      eta: "约 4–8 分钟",
      desc: "基于识别出的传感器与总线，生成可直接补全业务的初始化驱动模板"
    },
    {
      id: "adv:bom_optimize",
      featureId: "bom_optimize",
      title: "BOM 优化与替代建议",
      name: "bom_optimization.md",
      lang: "report",
      eta: "约 2–4 分钟",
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

    var bd = gen && gen.verification_breakdown;
    var bdHtml = "";
    if (bd && bd.netlist_coverage) {
      var stMap = {
        pass: { cls: "ok", text: "通过" },
        fail: { cls: "bad", text: "失败" },
        manual_check: { cls: "warn", text: "待确认" },
        static_only: { cls: "warn", text: "仅静态" },
        not_applicable: { cls: "", text: "不适用" },
        not_executed: { cls: "", text: "未执行" }
      };
      var rows = [
        ["网表覆盖", bd.netlist_coverage],
        ["GPIO 映射校验", bd.gpio_mapping]
      ];
      if (bd.hardware_constraints) {
        rows.push(["硬件约束 (L4)", bd.hardware_constraints]);
      }
      rows.push(
        ["极性及复用", bd.polarity_and_mux],
        ["C 语法检查", bd.c_syntax],
        ["目标 SDK 构建", bd.target_sdk_build],
        ["实板验证", bd.hardware_validation]
      );
      var rowHtml = rows.map(function (pair) {
        var dim = pair[1] || {};
        var st = stMap[dim.status] || { cls: "", text: dim.status || "—" };
        return '<tr><td class="bd-dim">' + esc(pair[0]) + '</td>' +
          '<td><span class="chip ' + esc(st.cls) + '">' + esc(st.text) + '</span></td>' +
          '<td class="bd-detail">' + esc(dim.display || "—") + "</td></tr>";
      }).join("");
      var modeNote = (bd.bringup_mode_summary && bd.bringup_mode_summary.note_zh) || "";
      bdHtml = '<div class="bd-card" data-role="verification-breakdown">' +
        '<div class="bd-head"><b>分项验证结果</b><span>拆分展示网表、GPIO、极性、语法与未执行环节</span></div>' +
        '<table class="bd-table"><thead><tr><th>验证维度</th><th>状态</th><th>详细证据</th></tr></thead><tbody>' + rowHtml + "</tbody></table>" +
        (modeNote ? '<div class="bd-note">' + esc(modeNote) + "</div>" : "") +
      "</div>";
    }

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

    $("traceView").innerHTML = kpis + bdHtml + '<div class="tl">' + tlHtml + "</div>";
  }

  function getActiveCodeBundle(fileId) {
    var targetFile = fileId || S.file;
    if (isFileInLlmMode(targetFile)) {
      return S.llmGenerateData;
    }
    return S.generateData;
  }

  function getBoardSlugName() {
    var ana = S.analyzeData && S.analyzeData.analysis;
    if (ana && ana.project_name) return String(ana.project_name);
    if (S.projectPath) return S.projectPath.split(/[\\/]/).pop() || "PinBridgeBoard";
    return "PinBridgeBoard";
  }

  function invalidateLlmArtifacts(reasonText) {
    var projPrefix = (S.projectPath || "") + "::";
    var advKeys = Object.keys(S.advCache || {}).filter(function (k) {
      return k.indexOf(projPrefix) === 0;
    });
    var hasModeLlm = Object.keys(S.fileViewMode || {}).some(function (k) {
      return S.fileViewMode[k] === "llm";
    });
    var hasRunningAdv = Object.keys(S.advTasks || {}).some(function (k) {
      return k.indexOf(projPrefix) === 0 && S.advTasks[k] && S.advTasks[k].running;
    });
    var hadStale = !!(
      S.llmGenerateData ||
      Object.keys(S.llmGeneratedKeys || {}).length ||
      hasModeLlm ||
      advKeys.length ||
      S.llmRunning ||
      hasRunningAdv
    );
    if (S.llmAbortCtrl) {
      try { S.llmAbortCtrl.abort(); } catch (e) {}
      S.llmAbortCtrl = null;
    }
    stopLlmTimer();
    S.llmRunning = false;
    Object.keys(S.advTasks || {}).forEach(function (k) {
      if (k.indexOf(projPrefix) !== 0) return;
      var tk = S.advTasks[k];
      if (tk && tk.abortCtrl) {
        try { tk.abortCtrl.abort(); } catch (e) {}
      }
      delete S.advTasks[k];
    });
    if (!hasAnyRunningAdvTask()) stopAdvTimer();
    advKeys.forEach(function (k) {
      delete S.advCache[k];
    });
    S.llmGenerateData = null;
    S.llmGeneratedKeys = {};
    S.llmConfigVersion = "";
    S.fileViewMode = { pins: "local", bringup: "local", report: "local", trace: "local" };
    S.llmLastDuration = null;
    S.llmMenuOpen = false;
    S.packSelectedMap = {};
    if (ADV_FEATURES.some(function (a) { return a.id === S.file; })) {
      S.file = "pins";
    }
    if (hadStale) {
      S.llmStatusKind = "warn";
      S.llmStatusText = reasonText || "引脚配置/HAL 已变更，旧 AI 生成代码已失效，如需 AI 版本请重新生成";
    } else {
      S.llmStatusKind = "";
      S.llmStatusText = "";
    }
    return hadStale;
  }

  function mergeLlmGenerateResult(genRes, requestedTargets, fallbackModel) {
    var prev = S.llmGenerateData || {};
    var artifacts = Object.assign({}, prev.artifacts);
    var sources = Object.assign({}, prev.fileSources);
    var next = genRes.artifacts || {};
    var llmMeta = genRes.llm || null;
    var okMap = {
      pins: !(genRes.ok === false && (!llmMeta || llmMeta.header_ok === false)),
      bringup: !(genRes.ok === false && (!llmMeta || llmMeta.source_ok === false)),
      report: !(genRes.ok === false && (!llmMeta || llmMeta.report_ok === false))
    };
    var source = {
      model: getBundleModelName(genRes) || fallbackModel || "模型生成",
      batch: (prev.batch || 0) + 1
    };
    var succeeded = [];
    LLM_CORE_TARGETS.forEach(function (t) {
      if (requestedTargets.indexOf(t.id) === -1) return;
      if (next[t.key] && okMap[t.id]) {
        artifacts[t.key] = next[t.key];
        sources[t.id] = source;
        S.llmGeneratedKeys[t.id] = true;
        succeeded.push(t.id);
      } else {
        delete artifacts[t.key];
        delete sources[t.id];
        delete S.llmGeneratedKeys[t.id];
        if (S.fileViewMode) S.fileViewMode[t.id] = "local";
      }
    });
    if (next.verify_trace_raw || next.verify_trace) {
      artifacts.verify_trace = next.verify_trace || [];
      artifacts.verify_trace_raw = next.verify_trace_raw || "";
      sources.trace = source;
    }
    S.llmConfigVersion = genRes.config_version || S.configVersion || "";
    S.llmGenerateData = Object.assign({}, genRes, {
      artifacts: artifacts, fileSources: sources, batch: source.batch
    });
    return succeeded;
  }

  function getBundleModelName(bundle, fileId) {
    var source = bundle && bundle.fileSources && bundle.fileSources[fileId];
    if (source) return source.model;
    return String(bundle && ((bundle.active_model && bundle.active_model.model) ||
      (bundle.llm && bundle.llm.model)) || "");
  }

  function shortModelLabel(name) {
    var s = String(name || "").trim();
    return s.length > 18 ? (s.slice(0, 17) + "…") : s;
  }

  function getActiveViewLabel(fileId) {
    var targetFile = fileId || S.file;
    if (isFileInLlmMode(targetFile)) {
      return getBundleModelName(S.llmGenerateData, targetFile) || "模型生成";
    }
    return "本机提取";
  }

  function formatSourceComposition(list, prefix) {
    if (!list || !list.length) return prefix + "：暂无文件";
    var localCnt = 0;
    var llmCnt = 0;
    list.forEach(function (it) {
      if (it.isLlm) llmCnt++;
      else localCnt++;
    });
    if (llmCnt === 0) return prefix + "：共 " + localCnt + " 项（全部为本机提取数据）";
    if (localCnt === 0) return prefix + "：共 " + llmCnt + " 项（全部为大模型生成数据）";
    return prefix + "：共 " + list.length + " 项（" + localCnt + " 本机数据 + " + llmCnt + " 模型数据）";
  }

  function collectExportableFiles() {
    var list = [];
    getActiveCoreFiles().forEach(function (f) {
      var isHal = HAL_FILES.some(function (hf) { return hf.id === f.id; });
      var usingLlm = !isHal && isFileInLlmMode(f.id);
      var bundle = usingLlm ? S.llmGenerateData : S.generateData;
      var art = (bundle && bundle.artifacts) || {};
      var content = art[f.key];
      if (content) {
        var mod = usingLlm ? getBundleModelName(bundle, f.id) : "";
        list.push({
          id: f.id,
          title: f.title,
          label: f.title + " (" + f.name + ")",
          filename: f.name,
          content: content,
          isLlm: usingLlm,
          sourceModel: mod,
          sourceBatch: usingLlm && bundle.fileSources ? (bundle.fileSources[f.id] || {}).batch : null,
          configVersion: usingLlm ? (S.llmConfigVersion || bundle.config_version || "") : (S.configVersion || bundle.config_version || ""),
          badgeText: usingLlm ? ("模型" + (mod ? (" · " + shortModelLabel(mod)) : "")) : "本机数据"
        });
      }
    });
    ADV_FEATURES.forEach(function (a) {
      var cached = S.advCache[advCacheKey(a.featureId)];
      if (cached && cached.content) {
        var amod = String(cached.model || "");
        list.push({
          id: a.id,
          title: a.title,
          label: a.title,
          filename: a.name,
          content: cached.content,
          isLlm: true,
          sourceModel: amod,
          configVersion: cached.config_version || S.configVersion || "",
          badgeText: "模型" + (amod ? (" · " + shortModelLabel(amod)) : "")
        });
      }
    });
    return list;
  }

  function renderSingleMenu(allItems) {
    var items = allItems || collectExportableFiles();
    var dlBtn = $("btnExportSingle");
    var togBtn = $("btnExportSingleToggle");
    var menuEl = $("exportSingleMenu");
    var sumEl = $("exportSingleSummary");
    var listEl = $("exportSingleList");
    var target = items.find(function (it) { return it.id === S.file; }) || items[0] || null;

    if (dlBtn) {
      dlBtn.disabled = !items.length;
      dlBtn.title = target ? ("下载当前文件：" + target.label + "（" + target.badgeText + "）") : "暂无已生成文件";
    }
    if (togBtn) {
      togBtn.disabled = !items.length;
      togBtn.setAttribute("aria-expanded", S.singleMenuOpen && items.length ? "true" : "false");
    }
    if (menuEl) {
      menuEl.classList.toggle("hidden", !S.singleMenuOpen || !items.length);
    }
    if (sumEl) {
      sumEl.textContent = formatSourceComposition(items, "列表来源");
    }
    if (listEl) {
      listEl.innerHTML = items.map(function (it) {
        var isCur = it.id === S.file;
        var srcCls = it.isLlm ? "llm" : "local";
        return '<button class="single-item' + (isCur ? " is-current" : "") + '" type="button" data-dl-id="' + esc(it.id) + '">' +
          '<span class="single-item-main">' +
            '<span class="single-item-title">' + esc(it.title || it.label) + "</span>" +
            (isCur ? '<span class="single-item-cur">当前</span>' : "") +
          "</span>" +
          '<span class="single-item-right">' +
            '<span class="src-badge ' + srcCls + '">' + esc(it.badgeText) + "</span>" +
            '<span class="single-item-file">' + esc(it.filename) + "</span>" +
          "</span>" +
        "</button>";
      }).join("");
    }
  }

  function getSelectedPackItems(allItems) {
    var items = allItems || collectExportableFiles();
    return items.filter(function (it) {
      return S.packSelectedMap[it.id] !== false;
    });
  }

  function computePackZipLabel(selectedItems) {
    if (!selectedItems || !selectedItems.length) return "本机提取";
    var llmItems = selectedItems.filter(function (it) { return !!it.isLlm; });
    if (!llmItems.length) return "本机提取";
    var mods = Array.from(new Set(llmItems.map(function (it) {
      return String(it.sourceModel || "模型生成").trim();
    })));
    var label = mods.length > 1 ? "多模型_" + mods.join("+") : mods[0];
    return llmItems.length === selectedItems.length ? label : "混合导出_本机+" + label;
  }

  function renderPackMenu(allItems) {
    var items = allItems || collectExportableFiles();
    items.forEach(function (it) {
      if (S.packSelectedMap[it.id] === undefined) {
        S.packSelectedMap[it.id] = true;
      }
    });

    var selectedItems = getSelectedPackItems(items);
    var hasAnyLlm = items.some(function (it) { return !!it.isLlm; });
    var zipBtn = $("btnExportZip");
    var togBtn = $("btnExportPackToggle");
    var menuEl = $("exportPackMenu");
    var sumEl = $("exportPackSummary");
    var listEl = $("exportPackList");
    var confirmBtn = $("btnPackConfirmZip");
    var llmOnlyBtn = $("btnPackSelectLlm");

    if (llmOnlyBtn) {
      llmOnlyBtn.classList.toggle("hidden", !hasAnyLlm);
    }
    if (zipBtn) {
      zipBtn.disabled = !items.length;
      if (!items.length) {
        zipBtn.textContent = "打包下载（共0个）";
      } else if (selectedItems.length === items.length) {
        zipBtn.textContent = "打包下载（共" + items.length + "个）";
      } else {
        zipBtn.textContent = "打包下载（已选 " + selectedItems.length + "/" + items.length + " 个）";
      }
    }
    if (togBtn) {
      togBtn.disabled = !items.length;
      togBtn.setAttribute("aria-expanded", S.packMenuOpen ? "true" : "false");
    }
    if (menuEl) {
      menuEl.classList.toggle("hidden", !S.packMenuOpen || !items.length);
    }
    if (sumEl) {
      sumEl.textContent = formatSourceComposition(selectedItems, "当前已选");
    }
    if (listEl) {
      listEl.innerHTML = items.map(function (it) {
        var checked = S.packSelectedMap[it.id] !== false;
        var srcCls = it.isLlm ? "llm" : "local";
        return '<label class="pack-item">' +
          '<input type="checkbox" data-pack-id="' + esc(it.id) + '"' + (checked ? " checked" : "") + ">" +
          '<span class="pack-name">' + esc(it.label) + "</span>" +
          '<span class="src-badge ' + srcCls + '">' + esc(it.badgeText) + "</span>" +
        "</label>";
      }).join("");
    }
    if (confirmBtn) {
      confirmBtn.disabled = !selectedItems.length;
      if (!selectedItems.length) {
        confirmBtn.textContent = "请至少勾选 1 个文件";
      } else {
        var selLocal = selectedItems.filter(function (it) { return !it.isLlm; }).length;
        var selLlm = selectedItems.length - selLocal;
        var partsTxt = [];
        if (selLocal > 0) partsTxt.push(selLocal + " 本机");
        if (selLlm > 0) partsTxt.push(selLlm + " 模型");
        confirmBtn.textContent = "确认打包（" + partsTxt.join(" + ") + "）";
      }
    }
  }

  function renderLlmGenMenu() {
    var ready = isCheckReadyForLlm();
    var act = S.modelsState && S.modelsState.active;
    var hasModel = !!(act && act.id && act.model);
    var selectedTargets = getSelectedLlmTargets();
    var totalTargets = LLM_CORE_TARGETS.length;
    var llmBtn = $("btnLlmGen");
    var togBtn = $("btnLlmGenToggle");
    var cancelLlmBtn = $("btnLlmCancel");
    var menuEl = $("llmGenMenu");
    var listEl = $("llmGenList");
    var confirmBtn = $("btnLlmConfirmGen");
    var cannotRun = S.llmRunning || !ready;

    if (cancelLlmBtn) {
      cancelLlmBtn.classList.toggle("hidden", !S.llmRunning);
    }

    if (llmBtn) {
      llmBtn.disabled = cannotRun;
      if (S.llmRunning) {
        var elapsed = S.llmStartAt ? ((performance.now() - S.llmStartAt) / 1000).toFixed(1) : "0.0";
        llmBtn.innerHTML = '<svg class="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke-dasharray="26 12"/></svg>' +
          '<span id="llmGenTimerText">模型生成中… 已耗时 ' + elapsed + "s</span>";
      } else {
        var countTag = (selectedTargets.length > 0 && selectedTargets.length < totalTargets)
          ? (" · " + selectedTargets.length + "项")
          : "";
        llmBtn.textContent = hasModel
          ? ("调用模型生成 (" + act.model + countTag + ")")
          : ("调用模型生成" + countTag);
      }
      if (!ready) {
        llmBtn.title = llmBlockReasonText();
      } else if (!hasModel) {
        llmBtn.title = "尚未配置大模型密钥 · 点击前往「模型设置」";
      } else {
        llmBtn.title = "调用当前生效模型 " + act.model + " 生成已选基础文件并通过引脚网表核对";
      }
    }

    if (togBtn) {
      togBtn.disabled = cannotRun;
      togBtn.setAttribute("aria-expanded", S.llmMenuOpen && !cannotRun ? "true" : "false");
      togBtn.title = ready ? "自定义勾选要由模型生成的基础文件" : llmBlockReasonText();
    }
    if (menuEl) {
      menuEl.classList.toggle("hidden", !S.llmMenuOpen || cannotRun);
    }
    if (listEl) {
      listEl.innerHTML = LLM_CORE_TARGETS.map(function (t) {
        var checked = S.llmSelectedMap[t.id] !== false;
        return '<label class="pack-item">' +
          '<input type="checkbox" data-llm-target="' + esc(t.id) + '"' + (checked ? " checked" : "") + ">" +
          '<span class="pack-name">' + esc(t.label) + "</span>" +
        "</label>";
      }).join("");
    }
    if (confirmBtn) {
      confirmBtn.disabled = !selectedTargets.length || cannotRun;
      confirmBtn.textContent = selectedTargets.length
        ? ("开始模型生成（" + selectedTargets.length + " 项）")
        : "请至少勾选 1 个文件";
    }
  }

  function renderExportToolbar() {
    renderLlmGenMenu();

    var items = collectExportableFiles();
    renderSingleMenu(items);
    renderPackMenu(items);

    var statusBar = $("llmStatusBar");
    var generatedCount = LLM_CORE_TARGETS.filter(function (t) { return !!S.llmGeneratedKeys[t.id]; }).length;
    if (statusBar) {
      if (S.llmStatusText) {
        statusBar.className = "llm-status-bar" + (S.llmStatusKind ? (" " + S.llmStatusKind) : "");
        statusBar.textContent = S.llmStatusText;
      } else if (S.llmGenerateData && generatedCount > 0) {
        statusBar.className = "llm-status-bar";
        if (isFileInLlmMode(S.file)) {
          statusBar.textContent = "当前正在查看大模型生成结果（" + getActiveViewLabel(S.file) + "）"
            + (S.llmLastDuration ? ("，最近生成耗时 " + S.llmLastDuration + "s") : "");
        } else if (hasLlmResultForFile(S.file)) {
          statusBar.textContent = "当前文件已生成模型版，正在查看本机数据 · 可点左侧「本机 ⇄」或右侧「查看模型结果」切换";
        } else {
          statusBar.textContent = "当前文件未由大模型生成，正在展示按网表提取的本机数据（已有 " + generatedCount + " 项大模型结果可切换）";
        }
      } else {
        statusBar.className = "llm-status-bar hidden";
        statusBar.textContent = "";
      }
    }
  }

  function updateLlmButtonTimerOnly() {
    var timerSpan = $("llmGenTimerText");
    if (!timerSpan || !S.llmRunning || !S.llmStartAt) return;
    var elapsed = ((performance.now() - S.llmStartAt) / 1000).toFixed(1);
    timerSpan.textContent = "模型生成中… 已耗时 " + elapsed + "s";
  }

  function startLlmTimer() {
    stopLlmTimer();
    S.llmStartAt = performance.now();
    S.llmTimerId = setInterval(updateLlmButtonTimerOnly, 100);
  }

  function stopLlmTimer() {
    if (S.llmTimerId) {
      clearInterval(S.llmTimerId);
      S.llmTimerId = null;
    }
  }

  function getAdvTask(reqKey) {
    return (S.advTasks && S.advTasks[reqKey]) || null;
  }

  function hasAnyRunningAdvTask() {
    return Object.keys(S.advTasks || {}).some(function (k) {
      return !!(S.advTasks[k] && S.advTasks[k].running);
    });
  }

  function updateAdvTimersOnly() {
    if (!hasAnyRunningAdvTask()) {
      stopAdvTimer();
      return;
    }
    var activeAdv = ADV_FEATURES.find(function (a) { return a.id === S.file; });
    if (activeAdv) {
      var curTask = getAdvTask(advCacheKey(activeAdv.featureId));
      if (curTask && curTask.running && curTask.startAt) {
        var curElapsed = ((performance.now() - curTask.startAt) / 1000).toFixed(1);
        var text = "模型生成中… 已耗时 " + curElapsed + "s";
        var t1 = $("advGenTimerText");
        if (t1) t1.textContent = text;
        var t2 = $("advGuideTimerText");
        if (t2) t2.textContent = text;
      }
    }
    ADV_FEATURES.forEach(function (a) {
      var tk = getAdvTask(advCacheKey(a.featureId));
      var badge = document.querySelector('[data-adv-badge="' + a.featureId + '"]');
      if (badge && tk && tk.running && tk.startAt) {
        var el = ((performance.now() - tk.startAt) / 1000).toFixed(1);
        badge.textContent = "生成中 " + el + "s";
      }
    });
  }

  function ensureAdvTimer() {
    if (!S.advTickTimerId && hasAnyRunningAdvTask()) {
      S.advTickTimerId = setInterval(updateAdvTimersOnly, 100);
    }
  }

  function stopAdvTimer() {
    if (S.advTickTimerId) {
      clearInterval(S.advTickTimerId);
      S.advTickTimerId = null;
    }
  }

  function renderCodePage() {
    var fileChanged = S.renderedFile !== S.file;
    S.renderedFile = S.file;
    if (fileChanged) { $("codeBox").scrollTop = 0; var codeCard = $("codeBox").closest(".code-card"); if (codeCard) codeCard.scrollTop = 0; }
    renderCompilerHint();
    renderExportToolbar();
    var halSel = $("halTargetSel");
    var halBadge = S.halSwitching ? '<span class="src-badge local">切换 HAL 中…</span>' : "";
    if (halSel && halSel.value !== (S.halTarget || "generic")) {
      halSel.value = S.halTarget || "generic";
    }
    var coreHtml = getActiveCoreFiles().map(function (f) {
      var isHal = HAL_FILES.some(function (hf) { return hf.id === f.id; });
      var hasModelVer = !isHal && hasLlmResultForFile(f.id);
      var inLlm = !isHal && isFileInLlmMode(f.id);
      var toggleHtml = isHal
        ? '<span class="src-badge local" style="margin-left:auto;font-size:11px;">HAL</span>'
        : (hasModelVer
          ? ('<button class="file-src-toggle' + (inLlm ? " is-llm" : "") + '" type="button" data-toggle-file-src="' + esc(f.id) + '" title="' + (inLlm ? "当前：模型生成版 · 点击切回本机数据" : "当前：本机数据 · 点击切换为模型生成版") + '">' + (inLlm ? "模型 ⇄" : "本机 ⇄") + "</button>")
          : ('<button class="file-src-toggle is-disabled" type="button" data-toggle-file-src="' + esc(f.id) + '" aria-disabled="true" title="使用模型生成后可切换（模型）版">本机 ⇄<span class="file-src-tip" role="tooltip">使用模型生成后可切换（模型）版</span></button>'));
      return '<div class="file' + (S.file === f.id ? " active" : "") + '" data-file="' + esc(f.id) + '" role="button" tabindex="0">' +
        '<div class="file-head-row"><span class="f-title">' + esc(f.title) + "</span>" + toggleHtml + '<span class="f-name">' + esc(f.name) + '</span></div>' +
        '<div class="d">' + esc(f.desc) + "</div></div>";
    }).join("");

    var advActive = ADV_FEATURES.some(function (a) { return a.id === S.file; });
    var advItemsHtml = S.advPanelOpen
      ? '<div class="adv-list" id="advFeatureList">' + ADV_FEATURES.map(function (a) {
          var key = advCacheKey(a.featureId);
          var tk = getAdvTask(key);
          var cachedItem = S.advCache[key];
          var badgeHtml = "";
          if (tk && tk.running) {
            var el = tk.startAt ? ((performance.now() - tk.startAt) / 1000).toFixed(1) : "0.0";
            badgeHtml = '<span class="adv-badge running" data-adv-badge="' + esc(a.featureId) + '">生成中 ' + el + "s</span>";
          } else if (cachedItem && cachedItem.content) {
            badgeHtml = '<span class="adv-badge done" data-adv-badge="' + esc(a.featureId) + '">已生成</span>';
          } else if (tk && tk.error) {
            badgeHtml = '<span class="adv-badge bad" data-adv-badge="' + esc(a.featureId) + '">失败</span>';
          }
          var etaHtml = a.eta ? ('<div><span class="adv-eta">预计耗时：' + esc(a.eta) + "</span></div>") : "";
          return '<div class="file adv-item' + (S.file === a.id ? " active" : "") + '" data-file="' + esc(a.id) + '" role="button" tabindex="0">' +
            '<div class="file-head-row"><span class="f-title">' + esc(a.title) + "</span>" + badgeHtml + "</div>" +
            '<div class="d">' + esc(a.desc) + "</div>" + etaHtml + "</div>";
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
    var toggleViewBtn = $("btnToggleCodeView");
    var llmDisclaimer = $("llmDisclaimerBar");
    var checkReady = isCheckReadyForLlm();

    var advCancelBtn = $("btnAdvCancel");

    if (advItem) {
      $("advBanner").classList.remove("hidden");
      if (llmDisclaimer) llmDisclaimer.classList.add("hidden");
      if (toggleViewBtn) toggleViewBtn.classList.add("hidden");
      $("traceSeg").classList.add("hidden");
      $("traceView").classList.add("hidden");

      var curReqKey = advCacheKey(advItem.featureId);
      var curTask = getAdvTask(curReqKey);
      var isThisRunning = !!(curTask && curTask.running);
      var cached = S.advCache[curReqKey];
      var advSrcBadge = (cached && cached.content)
        ? ('<span class="src-badge llm">模型生成 · ' + esc(cached.model || (act && act.model) || "LLM") + "</span>")
        : '<span class="src-badge llm">需模型生成</span>';
      $("fName").innerHTML = '<span class="n-title">' + esc(advItem.title) + '</span><span class="n-file">' + esc(advItem.name) + "</span>" + advSrcBadge;
      if (halBadge) $("fName").innerHTML += halBadge;
      $("fName").dataset.filename = advItem.name;
      $("fDesc").textContent = advItem.desc;

      var advBtn = $("btnAdvGen");
      advBtn.classList.toggle("hidden", !hasModel);
      if (advCancelBtn) advCancelBtn.classList.toggle("hidden", !isThisRunning);
      advBtn.disabled = isThisRunning || !checkReady;
      advBtn.title = checkReady ? ("独立调用当前模型生成「" + advItem.title + "」（支持多任务并行）") : llmBlockReasonText();
      if (isThisRunning) {
        var advElapsed = curTask.startAt ? ((performance.now() - curTask.startAt) / 1000).toFixed(1) : "0.0";
        advBtn.innerHTML = '<svg class="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke-dasharray="26 12"/></svg>' +
          '<span id="advGenTimerText">模型生成中… 已耗时 ' + advElapsed + "s</span>";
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
        var guideElapsed = (curTask && curTask.startAt) ? ((performance.now() - curTask.startAt) / 1000).toFixed(1) : "0.0";
        var guideBtnHtml = isThisRunning
          ? '<svg class="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke-dasharray="26 12"/></svg><span id="advGuideTimerText">模型生成中… 已耗时 ' + guideElapsed + "s</span>"
          : (checkReady ? "开始生成" : "请先完成一键体检");
        var cancelGuideHtml = isThisRunning
          ? '<button class="btn ghost sm btn-cancel-gen" type="button" data-cancel-adv="' + esc(advItem.featureId) + '">取消生成</button>'
          : "";
        var errHtml = (curTask && !isThisRunning && curTask.error)
          ? ('<div class="adv-err-bar">上次生成失败' + (curTask.lastElapsed ? ("（耗时 " + esc(curTask.lastElapsed) + "s）") : "") + "：" + esc(curTask.error) + "</div>")
          : "";
        $("advGuideView").innerHTML =
          '<div class="adv-guide-box">' +
            "<h3>" + esc(advItem.title) + "</h3>" +
            '<p class="adv-g-desc">' + esc(advItem.desc) + "。将基于当前工程真实解析的网表、引脚与 BOM 摘要独立生成（支持同时并行触发多项）。</p>" +
            '<div class="adv-g-warn">当前模型：' + esc(act.model) + (advItem.eta ? (" · 预计耗时：" + esc(advItem.eta)) : "") + "（视板卡规模与模型速度，思考模型可能更长；持续输出期间不会中断，可随时点取消）· 结果仅供参考</div>" +
            errHtml +
            '<div class="adv-g-acts">' +
              '<button class="btn sm" type="button" data-run-adv="' + esc(advItem.featureId) + '"' + (isThisRunning || !checkReady ? " disabled" : "") + ">" + guideBtnHtml + "</button>" +
              cancelGuideHtml +
            "</div>" +
          "</div>";
      }
      return;
    }

    $("advBanner").classList.add("hidden");
    $("advGuideView").classList.add("hidden");
    $("btnAdvGen").classList.add("hidden");
    if (advCancelBtn) advCancelBtn.classList.add("hidden");

    var fileHasLlm = hasLlmResultForFile(S.file);
    var showingLlm = isFileInLlmMode(S.file);
    if (toggleViewBtn) {
      toggleViewBtn.classList.toggle("hidden", !fileHasLlm);
      toggleViewBtn.classList.toggle("view-switch-active", showingLlm);
      toggleViewBtn.textContent = showingLlm ? "切回本机数据" : "查看模型结果";
    }
    if (llmDisclaimer) {
      llmDisclaimer.classList.toggle("hidden", !showingLlm);
    }

    var cur = getActiveCoreFiles().find(function (f) { return f.id === S.file; }) || FILES[0];
    var gen = getActiveCodeBundle(S.file);
    var curBadge = showingLlm
      ? ('<span class="src-badge llm">模型生成 · ' + esc(getBundleModelName(gen, S.file) || "LLM") + "</span>")
      : '<span class="src-badge local">本机数据</span>';
    $("fName").innerHTML = '<span class="n-title">' + esc(cur.title) + '</span><span class="n-file">' + esc(cur.name) + "</span>" + curBadge;
    if (halBadge) $("fName").innerHTML += halBadge;
    $("fName").dataset.filename = cur.name;
    $("fDesc").textContent = cur.desc;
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
    renderDiffSelectors();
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
    $("diffCanvas").innerHTML = renderBoardSvg(preview, tones, d.v1_project + " → " + d.v2_project, "cvSvgDiff", focusPart, true) +
      '<button class="cv-reset hidden" id="cvDiffReset" type="button">复位视图</button>';
    var focusRect = focusPart && LAYOUT_CACHE.cvSvgDiff ? LAYOUT_CACHE.cvSvgDiff[focusPart] : null;
    animateViewBox("cvSvgDiff", focusRect ? focusBoxForRect(focusRect) : DEFAULT_VB, "cvDiffReset");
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
    if (!layoutCheck || layoutCheck.has_pcb !== true || layoutCheck.pcb_skipped ||
        layoutCheck.visual_review_executed === true) return { visible: false };
    var info = getCurrentVisionInfo(layoutCheck);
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
    S.pcbZoom = 1;
    renderPcbLayoutPanel();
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
    var label = issue.code === "PCB_COMPONENT_OVERLAP_SUSPECT" ? "器件疑似重叠" :
      (issue.code === "PCB_SILKSCREEN_ON_PAD" ? "丝印压焊盘" : issue.code);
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
    renderVisionNoticeBanner(layout, banner);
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
      Number(counts.silkscreen_on_pad || 0) + ' 条';
    content.innerHTML = notice + '<div class="pcb-toolbar"><div class="seg" id="pcbViewSeg">' +
      '<button type="button" data-pcb-view="overview" class="' + (crop ? "" : "active") + '">整板总览</button>' +
      '<button type="button" data-pcb-view="crop" class="' + (crop ? "active" : "") + '"' +
      (first ? "" : " disabled") + '>局部异常视口</button></div>' +
      '<div class="pcb-zoom"><button class="btn ghost sm" type="button" id="btnPcbZoomOut" aria-label="缩小">−</button>' +
      '<span id="pcbZoomLabel" aria-live="polite"></span>' +
      '<button class="btn ghost sm" type="button" id="btnPcbZoomIn" aria-label="放大">+</button>' +
      '<button class="btn ghost sm" type="button" id="btnPcbZoomReset">复位</button></div></div>' +
      '<div class="pcb-body-grid"><div class="pcb-stage"><div class="pcb-stage-scroll" tabindex="0">' +
      (url ? '<div class="pcb-image-wrap"><img id="pcbSvgImg" class="pcb-svg-img" src="' + esc(url) +
        '" alt="' + esc(title) + '"></div>' : "暂未生成此视图") +
      '</div><div class="pcb-caption"><b>' + esc(title) + '</b><span>焊盘 ' + esc(stats.pads) +
      ' · 器件 ' + esc(stats.components) + '</span><span class="mono">' +
      pcbBounds(crop ? crop.view_bbox : layout.board_bbox) + '</span></div></div>' +
      '<div class="pcb-issue-list" id="pcbIssueList"><b>' + summary + '</b>' +
      (total ? issues.map(pcbIssueCard).join("") :
        '<div class="pcb-pass">未发现同面器件重叠或丝印压焊盘异常</div>') + '</div></div>';
    updatePcbZoom();
  }

  function updatePcbZoom() {
    var image = $("pcbSvgImg");
    var width = (S.pcbZoom * 100) + "%";
    if (image) image.parentNode.style.width = width;
    $("pcbZoomLabel").textContent = width;
    $("btnPcbZoomOut").disabled = !image || S.pcbZoom <= 0.5;
    $("btnPcbZoomIn").disabled = !image || S.pcbZoom >= 3;
    $("btnPcbZoomReset").disabled = !image;
  }

  function handlePcbAction(e) {
    var button = e.target.closest("button");
    if (!button) return;
    var idx = button.getAttribute("data-pcb-issue-idx");
    var view = button.getAttribute("data-pcb-view");
    if (idx === null && !view) {
      var reset = button.id === "btnPcbZoomReset";
      S.pcbZoom = reset ? 1 : Math.max(0.5, Math.min(3, S.pcbZoom + (button.id === "btnPcbZoomIn" ? 0.25 : -0.25)));
      updatePcbZoom();
      if (reset) $("pcbPanelContent").querySelector(".pcb-stage-scroll").scrollTo(0, 0);
      return;
    }
    var scroll = $("pcbIssueList").scrollTop;
    if (idx !== null) {
      view = S.pcbSelectedIssueIdx === Number(idx) ? "overview" : "crop";
      S.pcbSelectedIssueIdx = Number(idx);
    }
    if (view === "overview") resetPcbView();
    else {
      if (idx === null) S.pcbSelectedIssueIdx = null;
      S.pcbViewMode = "crop";
      S.pcbZoom = 1;
      renderPcbLayoutPanel();
    }
    $("pcbIssueList").scrollTop = scroll;
    var selector = idx !== null ? '[data-pcb-issue-idx="' + Number(idx) + '"]' : '[data-pcb-view="' + view + '"]';
    $("pcbPanelContent").querySelector(selector).focus({ preventScroll: true });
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
      box.innerHTML = preview + renderVisionNoticeBanner(layout) + '<span class="chip warn">渲染失败</span>' + pcbFailureHtml(layout);
      return;
    }
    if (S.layKind === "pcb" && (S.layData.pcb_skipped || S.layData.has_pcb === false || layout.pcb_skipped || layout.has_pcb === false)) {
      box.innerHTML = preview + '<div class="empty"><b>当前工程未含 PCB 板图（已跳过 PCB 检查）</b>' +
        esc(S.layData.message || "仅包含原理图时，主流程完全正常，无需阻断。") + "</div>";
      return;
    }
    if (S.layKind === "pcb") {
      preview += renderVisionNoticeBanner(S.layData.layout_check);
      if (layout.overview_url) {
        preview += '<div class="pcb-stage pcb-preview"><div class="pcb-stage-scroll">' +
          '<img class="pcb-svg-img" src="' + esc(layout.overview_url) + '" alt="PCB 整板总览">' +
          '</div><div class="pcb-caption">整板总览</div></div>';
      }
    }
    var items = S.layData.items || [];
    if (!items.length) {
      box.innerHTML = preview + '<div class="empty"><b>暂无扫描项</b>' + esc(S.layData.message || "") + "</div>";
      return;
    }
    box.innerHTML = preview + '<div class="lay-grid">' + items.map(function (it, i) {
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
  function dedupeModels(list) {
    var seen = {};
    var out = [];
    (list || []).forEach(function (item) {
      var v = String(item === undefined || item === null ? "" : item).trim();
      if (!v || seen[v]) return;
      seen[v] = true;
      out.push(v);
    });
    return out;
  }

  function presetMeta(pid) {
    return (S.modelsState.presets || []).find(function (p) { return p.id === pid; }) || (S.modelsState.presets || [])[0];
  }

  function renderModelsPage() {
    renderPcbLayoutPanel();
    if (S.page === "layout") renderLayoutPage();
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
        var mList = dedupeModels(m.models || []);
        var curModel = (isAct && st.active && st.active.model)
          ? st.active.model
          : (m.default_model || mList[0] || "");
        if (curModel && mList.indexOf(curModel) === -1) {
          mList = dedupeModels([curModel].concat(mList));
        }
        var modelPickHtml = mList.length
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

  function renderDiscoverPanel() {
    var panel = $("discoverPanel");
    if (!panel) return;
    panel.classList.toggle("hidden", !S.discoverOpen);

    var rawQuery = String(S.discoverQuery || "");
    var clearBtn = $("btnClearDiscoverSearch");
    if (clearBtn) clearBtn.classList.toggle("hidden", !rawQuery);

    if (!S.discoverOpen) return;

    var pickedSet = {};
    S.formModels = dedupeModels(S.formModels);
    S.formModels.forEach(function (id) { pickedSet[id] = true; });

    var allCandidates = dedupeModels(S.discoverModels.concat(S.formModels));
    var kw = rawQuery.trim().toLowerCase();
    var terms = kw ? kw.split(/\s+/).filter(Boolean) : [];
    var filtered = terms.length
      ? allCandidates.filter(function (id) {
          var low = id.toLowerCase();
          return terms.every(function (t) { return low.indexOf(t) !== -1; });
        })
      : allCandidates.slice();

    filtered.sort(function (a, b) {
      var pa = pickedSet[a] ? 0 : 1;
      var pb = pickedSet[b] ? 0 : 1;
      if (pa !== pb) return pa - pb;
      if (kw) {
        var la = a.toLowerCase();
        var lb = b.toLowerCase();
        var preA = la.indexOf(kw) === 0 ? 0 : 1;
        var preB = lb.indexOf(kw) === 0 ? 0 : 1;
        if (preA !== preB) return preA - preB;
      }
      return a.toLowerCase().localeCompare(b.toLowerCase());
    });

    $("discoverMeta").textContent = terms.length
      ? ("匹配 " + filtered.length + " / 共 " + allCandidates.length + " 个")
      : ("共 " + allCandidates.length + " 个");

    if (!filtered.length) {
      $("discoverList").innerHTML = '<div class="discover-empty">' +
        (allCandidates.length ? "没有匹配关键词的模型，请换个关键词或使用下方手动添加模型 ID。" : "暂无可选模型，请点击检测或使用下方手动添加模型 ID。") +
        "</div>";
      return;
    }

    $("discoverList").innerHTML = filtered.map(function (id) {
      var picked = !!pickedSet[id];
      var isCurrent = picked && S.formSelectedModel === id;
      return '<div class="discover-row' + (picked ? " picked" : "") + '">' +
        '<div class="discover-info">' +
          '<span class="discover-id">' + esc(id) + "</span>" +
          (isCurrent ? '<span class="discover-tags"><span class="chip ok">当前使用</span></span>' : "") +
        "</div>" +
        '<button class="btn ' + (picked ? "quiet" : "ghost") + ' sm" data-pick-toggle="' + esc(id) + '" type="button">' +
          (picked ? "取消选用" : "选用") +
        "</button></div>";
    }).join("");
  }

  function renderModelPicker() {
    S.formModels = dedupeModels(S.formModels);
    if (S.formSelectedModel && S.formModels.indexOf(S.formSelectedModel) === -1) {
      S.formSelectedModel = S.formModels[0] || "";
    } else if (!S.formSelectedModel && S.formModels.length) {
      S.formSelectedModel = S.formModels[0];
    }

    var sel = $("formActiveModel");
    if (S.formModels.length) {
      sel.disabled = false;
      sel.innerHTML = S.formModels.map(function (mn) {
        return '<option value="' + esc(mn) + '"' + (mn === S.formSelectedModel ? " selected" : "") + ">" + esc(mn) + "</option>";
      }).join("");
      sel.value = S.formSelectedModel;
    } else {
      sel.disabled = true;
      sel.innerHTML = '<option value="">暂未选用模型（请先检测或手动添加）</option>';
    }
    $("selectedModelCount").textContent = S.formModels.length ? ("已选用 " + S.formModels.length + " 个") : "未选用";

    var btnDisc = $("btnDiscoverModels");
    btnDisc.disabled = !!S.discoverLoading;
    btnDisc.innerHTML = S.discoverLoading
      ? '<svg class="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke-dasharray="26 12"/></svg><span>检测中…</span>'
      : "检测可用模型";

    var hasList = S.discoverModels.length > 0 || S.formModels.length > 0;
    var btnTog = $("btnToggleDiscoverPanel");
    btnTog.classList.toggle("hidden", !hasList);
    btnTog.textContent = S.discoverOpen ? "收起模型列表" : "展开模型列表";

    var stEl = $("discoverStatus");
    if (S.discoverMessage) {
      stEl.className = "help" + (S.discoverSource === "remote" ? " ok" : (S.discoverSource === "fallback" ? " warn" : (S.discoverSource === "blocked" ? " err" : "")));
      stEl.textContent = S.discoverMessage;
    } else {
      stEl.className = "help";
      stEl.textContent = "可直接切换已选用模型；点击「检测可用模型」可在线拉取并勾选更多模型加入此下拉栏。";
    }

    $("customModelBox").classList.toggle("hidden", !S.customModelOpen);
    $("btnToggleCustomModel").textContent = S.customModelOpen ? "- 收起自定义模型输入框" : "+ 手动添加自定义模型 ID";

    renderDiscoverPanel();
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
    S.formModels = (p && p.default_model) ? [p.default_model] : [];
    S.formSelectedModel = S.formModels[0] || "";
    S.discoverModels = [];
    S.discoverOpen = false;
    S.discoverLoading = false;
    S.discoverQuery = "";
    S.discoverSource = "";
    S.discoverMessage = "";
    S.customModelOpen = false;
    if ($("discoverSearch")) $("discoverSearch").value = "";
    if ($("customModelInput")) $("customModelInput").value = "";
    S.advOpen = false;
    setFormMode("preset");
    renderModelPicker();
  }

  /* =========================================================
   * 11. 数据加载与动作调度
   * ========================================================= */
  function clearProjectResults() {
    S.analyzeData = null;
    S.pinoutSelectedPin = null;
    S.generateData = null;
    S.locatePart = null;
    S.locateId = null;
    S.layData = null;
    S.layOpen = {};
    S.checkDone = false;
    S.ranOnce = false;
    S.lastCheck = "--:--:--";
    S.renderedFile = null;
    resetPcbView();
    renderTop();
    renderCheckPage();
    renderCodePage();
    if (S.page === "layout") renderLayoutPage();
  }

  function loadProject(path, mcu) {
    if (!path) return Promise.resolve();
    var reqId = ++S.loadSeq;
    ++S.halSeq;
    ++S.overrideGenSeq;
    S.halSwitching = false;
    function current() { return reqId === S.loadSeq && path === S.projectPath; }
    S.running = false;
    $("runBar").classList.remove("on");
    S.projectPath = path;
    S.projectLoading = true;
    S.checkDone = false;
    if (S.llmAbortCtrl) {
      try { S.llmAbortCtrl.abort(); } catch (e) {}
      S.llmAbortCtrl = null;
    }
    Object.keys(S.advTasks || {}).forEach(function (k) {
      var tk = S.advTasks[k];
      if (tk && tk.abortCtrl) {
        try { tk.abortCtrl.abort(); } catch (e) {}
      }
    });
    stopLlmTimer();
    stopAdvTimer();
    if (S.syncTimerId) {
      clearTimeout(S.syncTimerId);
      S.syncTimerId = null;
    }
    S.syncing = false;
    S.llmRunning = false;
    S.advTasks = {};
    $("btnSync").disabled = false;
    S.llmGenerateData = null;
    S.llmGeneratedKeys = {};
    S.configVersion = "";
    S.llmConfigVersion = "";
    S.fileViewMode = { pins: "local", bringup: "local", report: "local", trace: "local" };
    S.llmLastDuration = null;
    S.llmStatusText = "";
    S.llmStatusKind = "";
    S.llmMenuOpen = false;
    S.singleMenuOpen = false;
    S.packMenuOpen = false;
    S.packSelectedMap = {};
    S.pinReviewOpen = false;
    S.pinReviewDraft = {};
    if (HAL_FILES.some(function (hf) { return hf.id === S.file; })) {
      S.file = "pins";
    }
    clearProjectResults();
    return Api.analyze(path, mcu, false, null).then(function (anaRes) {
      if (!current()) return false;
      S.analyzeData = anaRes;
      S.pinReviewDraft = {};
      var prSum = anaRes.pin_review && anaRes.pin_review.summary;
      if (prSum && (prSum.changed_reconfirm_count > 0 || prSum.unknown_polarity_count > 0)) {
        S.pinReviewOpen = true;
      }
      resetPcbView();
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
        S.projectLoading = false;
        S.checkDone = false;
        renderTop(); renderCheckPage(); renderCodePage();
        if (S.page === "layout" && S.layOn) refreshLayoutCheck();
        return null;
      }
      return Api.generate(path, mcu, false, false).then(function (genRes) {
        if (!current()) return false;
        S.generateData = genRes;
        S.configVersion = genRes.config_version || "";
        S.ranOnce = true;
        S.projectLoading = false;
        S.checkDone = true;
        S.renderedFile = null;
        renderTop(); renderCheckPage(); renderCodePage();
        if (S.page === "layout" && S.layOn) refreshLayoutCheck();
      });
    }).catch(function (err) {
      if (!current()) return false;
      S.projectLoading = false;
      clearProjectResults();
      toast(err.message || "读取工程失败", "bad");
    });
  }

  var RUN_STEPS = ["读取工程", "识别主控", "核对引脚", "编译检查"];
  function runCheckAnimated() {
    if (S.running || S.projectLoading || !S.projectPath || isIncompleteProject()) return;
    var path = S.projectPath, seq = S.loadSeq, reqId = ++S.checkSeq;
    function current() {
      return S.running && reqId === S.checkSeq && seq === S.loadSeq && path === S.projectPath;
    }
    var finished = false;
    S.running = true;
    S.checkDone = false;
    S.renderedFile = null;
    renderCodePage();
    var btn = $("btnRun"), bar = $("runBar");
    var segs = bar.querySelectorAll("i");
    btn.disabled = true;
    bar.classList.add("on");
    Array.prototype.forEach.call(segs, function (s) { s.classList.remove("done"); });

    var stepIdx = 0;
    function tick() {
      if (!current() || finished) return;
      if (stepIdx < RUN_STEPS.length) {
        btn.innerHTML = '<span class="run-dot"></span>' + RUN_STEPS[stepIdx];
        if (segs[stepIdx]) segs[stepIdx].classList.add("done");
        stepIdx++;
        setTimeout(tick, 320);
      }
    }
    tick();

    return Promise.all([
      Api.analyze(path, S.mcuOverride, false, null),
      Api.generate(path, S.mcuOverride, false, false)
    ]).then(function (pair) {
      if (!current()) return;
      S.analyzeData = pair[0];
      resetPcbView();
      S.generateData = pair[1];
      S.configVersion = (pair[1] && pair[1].config_version) || "";
      S.recentProjects = pair[0].recent_projects || S.recentProjects;
      S.lastCheck = nowStr();
      S.ranOnce = true;
      setTimeout(function () {
        if (!current()) return;
        finished = true;
        btn.innerHTML = "✓ 体检完成";
        Array.prototype.forEach.call(segs, function (s) { s.classList.add("done"); });
        setTimeout(function () {
          if (!current()) return;
          S.running = false;
          S.checkDone = !isIncompleteProject();
          S.renderedFile = null;
          bar.classList.remove("on");
          renderTop(); renderCheckPage(); renderCodePage();
          var ana = S.analyzeData.analysis;
          toast("体检完成 · " + ana.component_count + " 器件 / " + ana.net_count + " 网络");
        }, 450);
      }, 650);
    }).catch(function (err) {
      if (!current()) return;
      S.running = false;
      S.checkDone = false;
      bar.classList.remove("on");
      renderTop();
      renderCodePage();
      toast(err.message || "体检执行失败", "bad");
    });
  }

  function refreshLayoutCheck() {
    if (!S.projectPath || !S.layOn || S.projectLoading || !S.analyzeData) return;
    var seq = S.loadSeq, layReq = ++S.layoutSeq;
    var path = S.projectPath, kind = S.layKind;
    S.layData = null;
    renderLayoutPage();
    return Api.layoutCheck(path, kind).then(function (res) {
      if (layReq !== S.layoutSeq || seq !== S.loadSeq || path !== S.projectPath || kind !== S.layKind) return false;
      S.layData = res;
      renderLayoutPage();
      return res;
    }).catch(function (err) {
      if (layReq !== S.layoutSeq || seq !== S.loadSeq || path !== S.projectPath || kind !== S.layKind) return false;
      toast(err.message || "图面扫描失败", "bad");
      return false;
    });
  }

  function runDiffNow() {
    if (!S.v1Path || !S.v2Path) { toast("请先选择 V1 与 V2 工程", "warn"); return Promise.resolve(null); }
    var v1 = S.v1Path, v2 = S.v2Path, reqId = ++S.diffSeq;
    return Api.diff(v1, v2, false, null).then(function (res) {
      if (reqId !== S.diffSeq || v1 !== S.v1Path || v2 !== S.v2Path) return null;
      S.diffData = res;
      S.hlPart = null; S.hlAll = false; S.hlTone = "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      renderDiffPage();
      toast("改版对比完成");
      return res;
    }).catch(function (err) {
      if (reqId !== S.diffSeq || v1 !== S.v1Path || v2 !== S.v2Path) return null;
      toast(err.message || "改版对比失败", "bad");
      return null;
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
    if (page === "diff") renderDiffPage();
    if (page === "layout" && S.layOn && S.projectPath) refreshLayoutCheck();
    if (page === "model") renderModelsPage();
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  function applyModels(models) {
    // A pending status poll may still contain the previous selection.
    S.statusSeq++;
    S.modelsState = models;
  }

  function applyStatus(st) {
    S.status = st;
    if (S.modelsState && st.active_vision) {
      S.modelsState.active_vision = st.active_vision;
      S.modelsState.active = st.active_model || (st.active_vision.model ? st.active_vision : null);
      if (S.page === "model") renderModelsPage();
      else {
        renderPcbLayoutPanel();
        if (S.page === "layout") renderLayoutPage();
      }
      renderCodePage();
    }
    renderTop();
  }

  function refreshEdaStatus(showToast) {
    var now = Date.now();
    if (!showToast && (now - (S.lastStatusPoll || 0) < 5000)) return;
    S.lastStatusPoll = now;
    var poll = ++S.statusSeq;
    Api.getStatus(!!showToast).then(function (st) {
      if (poll !== S.statusSeq) return;
      if (st && st.ok) {
        applyStatus(st);
        if (showToast) {
          var eda = st.eda || {};
          toast(eda.message || "已刷新嘉立创连接状态", eda.connected ? undefined : "warn");
        }
      }
    }).catch(function () {
      if (poll === S.statusSeq && showToast) toast("刷新连接状态失败", "bad");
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
      S.diffSeq++;
      renderDiffSelectors();
      S.diffData = null;
      S.hlPart = null; S.hlAll = false; S.hlTone = "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      renderDiffPage();
      return;
    }
    S.mcuOverride = null;
    loadProject(clean, null).then(function (loaded) { if (loaded !== false) goPage("check"); });
  }

  function openPathModal(target) {
    S.pickTarget = (typeof target === "string" && (target === "v1" || target === "v2")) ? target : "main";
    $("pathModal").classList.add("open");
    $("pathInput").value = "";
    $("pathHelp").className = "help";
    $("pathHelp").textContent = S.pickTarget === "main"
      ? "支持直接输入 .eprj3 工程目录或网页导出的 .epro2 文件路径（自动去引号），或点下方系统选择框。"
      : ("正在为改版对比挑选「" + S.pickTarget.toUpperCase() + "」工程目录、.eprj3 或 .epro2 文件。");
    setTimeout(function () { $("pathInput").focus(); }, 40);
  }
  function closePathModal() { $("pathModal").classList.remove("open"); }

  function syncToEda(targets, projectPath, opts) {
    opts = opts || {};
    if (S.syncing) return Promise.resolve(null);
    var btn = opts.button || null;
    if (S.syncTimerId) {
      clearTimeout(S.syncTimerId);
      S.syncTimerId = null;
    }
    S.syncing = true;
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<svg class="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke-dasharray="26 12"/></svg><span>打开工程定位中…</span>';
    }
    var seq = S.loadSeq;
    return Api.highlight(targets, null, projectPath).then(function (res) {
      if (seq !== S.loadSeq) return null;
      S.syncing = false;
      if (res && res.offline) {
        if (btn) {
          btn.disabled = false;
          updateSyncButton();
        }
        if (!opts.silentOffline) {
          toast(res.message || "已在工作台画布预览中完成定位", "warn");
        }
        return res;
      }
      if (btn) {
        btn.disabled = false;
        if (res && res.ok) {
          btn.classList.add("ok");
          btn.innerHTML = "✓ 已跳转定位";
        } else {
          updateSyncButton();
        }
      }
      if (res && res.message) {
        toast(res.message, res.ok ? undefined : "warn");
      }
      var poll = ++S.statusSeq;
      Api.getStatus(false).then(function (st) {
        if (poll !== S.statusSeq || seq !== S.loadSeq) return;
        if (st && st.ok) {
          applyStatus(st);
          updateSyncButton();
        }
      }).catch(function () {});
      if (res && res.ok) {
        S.syncTimerId = setTimeout(function () {
          S.syncTimerId = null;
          updateSyncButton();
        }, 1200);
      }
      return res;
    }).catch(function (err) {
      if (seq !== S.loadSeq) return null;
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

    if ($("halTargetSel")) {
      $("halTargetSel").addEventListener("change", function () {
        ++S.overrideGenSeq;
        var prevHal = S.halTarget || "generic";
        S.halTarget = this.value || "generic";
        var reqId = ++S.halSeq, reqLoadSeq = S.loadSeq, reqPath = S.projectPath, reqConfigVersion = S.configVersion;
        var staleMsg = "HAL 目标已变更，旧 AI 生成代码已失效，如需 AI 版本请重新生成";
        if (!S.projectPath || isIncompleteProject() || S.running) {
          S.halSwitching = false;
          if (invalidateLlmArtifacts(staleMsg)) {
            renderCodePage();
            toast(staleMsg, "warn");
          }
          return;
        }
        var invalidated = invalidateLlmArtifacts(staleMsg);
        S.halSwitching = true;
        renderCodePage();
        Api.generate(S.projectPath, S.mcuOverride, false, false).then(function (genRes) {
          if (reqId !== S.halSeq || reqLoadSeq !== S.loadSeq || reqPath !== S.projectPath || reqConfigVersion !== S.configVersion) return;
          S.halSwitching = false;
          S.generateData = genRes;
          S.configVersion = genRes.config_version || "";
          var activeList = getActiveCoreFiles();
          if (!activeList.some(function (f) { return f.id === S.file; })) {
            S.file = "pins";
          }
          S.renderedFile = null;
          renderCheckPage();
          renderCodePage();
          var halMsgMap = {
            stm32: "已生成 STM32 HAL 适配层骨架",
            stc51: "已生成 STC51 (8051/SDCC) HAL 适配层",
            esp32: "已生成 ESP32 适配骨架（纯输入脚硬禁输出，需接入 ESP-IDF 工具链编译）",
            ch32: "已生成 CH32 适配骨架（自动去重端口时钟，需接入 WCH SDK 工具链编译）"
          };
          var baseMsg = halMsgMap[S.halTarget] || "已切换回通用 HAL 模板";
          if (genRes.preserved_user_hal_files && genRes.preserved_user_hal_files.length) {
            toast("已保留手工修改的 HAL 文件，新模板另存为: " + genRes.preserved_user_hal_files.join(", "), "warn");
          } else if (invalidated || genRes.ai_cache_invalidated) {
            toast(baseMsg + "；旧 AI 生成代码已失效，如需 AI 版本请重新生成", "warn");
          } else {
            toast(baseMsg);
          }
        }).catch(function (err) {
          if (reqId !== S.halSeq || reqLoadSeq !== S.loadSeq || reqPath !== S.projectPath || reqConfigVersion !== S.configVersion) return;
          S.halSwitching = false;
          S.halTarget = prevHal;
          if ($("halTargetSel")) $("halTargetSel").value = prevHal;
          renderCodePage();
          toast(err.message || "切换 HAL 目标失败", "bad");
        });
      });
    }
    $("btnRun").addEventListener("click", runCheckAnimated);
    if ($("btnPinReviewToggle")) {
      $("btnPinReviewToggle").addEventListener("click", function () {
        S.pinReviewOpen = !S.pinReviewOpen;
        renderPinReviewPanel();
      });
    }
    if ($("pinReviewFilterSeg")) {
      $("pinReviewFilterSeg").addEventListener("click", function (e) {
        var btn = e.target.closest("button[data-prfilter]");
        if (!btn) return;
        S.pinReviewFilter = btn.getAttribute("data-prfilter") || "pending";
        S.pinReviewOpen = true;
        renderPinReviewPanel();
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
          renderCheckCanvasArea();
          toast("已在画布预览定位 " + part);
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
            renderPinoutPreviewPanel();
          }).catch(function () {
            if (!current() || snapshot !== S.analyzeData) return;
            snapshot.pinout_preview = { reason_zh: "预演刷新失败，请重新体检。" };
            renderPinoutPreviewPanel();
          });
        }
        S.pinReviewDraft = {};
        S.configVersion = reqConfigVersion;
        S.generateData = null;
        S.renderedFile = null;
        var staleMsg = (reset ? "引脚配置已重置" : "引脚配置已变更") + "，旧 AI 生成代码已失效，如需 AI 版本请重新生成";
        var invalidated = invalidateLlmArtifacts(staleMsg);
        renderCheckPage();
        renderCodePage();
        return Api.generate(reqPath, S.mcuOverride, false, false).then(function (genRes) {
          if (!current() || reqConfigVersion !== S.configVersion) return;
          S.generateData = genRes;
          S.configVersion = genRes.config_version || reqConfigVersion || "";
          S.renderedFile = null;
          renderCheckPage();
          renderCodePage();
          var msg = (reset ? "已恢复自动识别" : "已保存引脚确认") + "并重新生成代码";
          if (invalidated || res.ai_cache_invalidated || genRes.ai_cache_invalidated) {
            toast(msg + "；旧 AI 生成代码已失效，如需 AI 版本请重新生成", "warn");
          } else {
            toast(msg);
          }
        }).catch(function () {
          if (!current() || reqConfigVersion !== S.configVersion) return;
          S.generateData = null;
          S.llmStatusKind = "bad";
          S.llmStatusText = "引脚配置已更新但代码重新生成失败，旧代码已作废，请重试生成后再导出";
          renderCheckPage();
          renderCodePage();
          toast(S.llmStatusText, "bad");
        });
      }).catch(function (err) {
        if (!current()) return;
        toast(err.message || (reset ? "重置引脚确认失败" : "保存引脚确认失败"), "bad");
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
    $("btnPcbPanelToggle").addEventListener("click", function () {
      S.pcbPanelOpen = !S.pcbPanelOpen;
      renderPcbLayoutPanel();
    });
    $("pcbPanelContent").addEventListener("click", handlePcbAction);
    document.addEventListener("click", function (e) {
      if (e.target.closest("[data-pcb-go-model]")) goPage("model");
    });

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
        $("pathHelp").textContent = "请先填写工程目录、.eprj3 索引或 .epro2 文件路径。";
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
      var nextId = b.getAttribute("data-locate");
      if (S.locateId === nextId) {
        S.locateId = null;
        S.locatePart = null;
        updateCheckLocateVisuals();
        toast("已取消定位");
        return;
      }
      S.locateId = nextId;
      S.locatePart = b.getAttribute("data-part");
      updateCheckLocateVisuals();
      var avail = getEdaSyncAvailability();
      if (!S.syncing && avail.canAutoSync && S.projectPath && !isIncompleteProject() && S.locatePart) {
        syncToEda({ components: [S.locatePart] }, S.projectPath, { button: $("btnSync"), silentOffline: true });
      } else {
        toast("已定位到 " + S.locatePart + (avail.canManualSync ? "" : "（工作台离线预览）"));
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
      if (isCheckMcu(pid) && !match) {
        toast("主控为静态标识，未加入高亮选择", "warn");
        return;
      }
      var nextId = match ? match.id : null;
      if (S.locatePart === pid && S.locateId === nextId) {
        S.locatePart = null;
        S.locateId = null;
        updateCheckLocateVisuals();
        toast("已取消定位");
        return;
      }
      S.locatePart = pid;
      S.locateId = nextId;
      updateCheckLocateVisuals();
      if (match) {
        var cardEl = document.querySelector('#diagList .diag[data-diag="' + match.id + '"]');
        if (cardEl) cardEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      var avail = getEdaSyncAvailability();
      if (!S.syncing && avail.canAutoSync && S.projectPath && !isIncompleteProject()) {
        syncToEda({ components: [pid] }, S.projectPath, { button: $("btnSync"), silentOffline: true });
      } else {
        toast("已定位到 " + pid + (avail.canManualSync ? "" : "（工作台离线预览）"));
      }
    });

    $("btnSync").addEventListener("click", function () {
      if (!checkHasFindings() && isCheckMcu(S.locatePart)) {
        toast("当前无异常器件需要高亮（主控仅作静态标识）", "warn");
        return;
      }
      var avail = getEdaSyncAvailability();
      if (!avail.canManualSync) {
        toast(avail.tip, "warn");
        return;
      }
      if (S.syncing || isIncompleteProject() || !S.locatePart) {
        toast("先选一条带器件位号的诊断「定位」", "warn");
        return;
      }
      syncToEda({ components: [S.locatePart] }, S.projectPath, { button: $("btnSync") });
    });

    function cancelAdvancedFeature(featureId) {
      var reqKey = advCacheKey(featureId);
      var tk = getAdvTask(reqKey);
      if (!tk || !tk.running) return;
      if (tk.abortCtrl) {
        try { tk.abortCtrl.abort(); } catch (e) {}
      }
      tk.running = false;
      tk.abortCtrl = null;
      tk.error = "";
      if (!hasAnyRunningAdvTask()) stopAdvTimer();
      renderCodePage();
      toast("已取消「" + tk.title + "」生成");
    }

    // 代码与报告
    function triggerAdvancedFeature(featureId) {
      if (!isCheckReadyForLlm()) {
        toast(llmBlockReasonText(), "warn");
        return;
      }
      var act = S.modelsState && S.modelsState.active;
      if (!act || !act.id) {
        toast("尚未配置大模型密钥，请前往「模型设置」或直接向 Agent 索要", "warn");
        return;
      }
      var reqProjectPath = S.projectPath;
      var reqMcu = S.mcuOverride || null;
      var reqKey = advCacheKey(featureId);
      var existingTask = getAdvTask(reqKey);
      if (existingTask && existingTask.running) {
        toast("「" + existingTask.title + "」正在生成中，无需重复触发", "warn");
        return;
      }
      var featMeta = ADV_FEATURES.find(function (a) { return a.featureId === featureId; });
      var featTitle = featMeta ? featMeta.title : "高级功能";
      var startAt = performance.now();
      var abortCtrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
      S.advTasks[reqKey] = {
        running: true,
        startAt: startAt,
        featureId: featureId,
        title: featTitle,
        model: act.model || act.name || "",
        error: "",
        lastElapsed: "",
        abortCtrl: abortCtrl
      };
      ensureAdvTimer();
      renderCodePage();
      toast("正在独立调用 " + (act.model || act.name) + " 生成「" + featTitle + "」…");
      var requestTask = S.advTasks[reqKey];
      Api.advancedFeature(reqProjectPath, featureId, reqMcu, abortCtrl ? abortCtrl.signal : undefined).then(function (res) {
        if (S.advTasks[reqKey] !== requestTask) return;
        var isSameProject = reqProjectPath === S.projectPath && (reqMcu || "") === (S.mcuOverride || "");
        var elapsed = ((performance.now() - startAt) / 1000).toFixed(1);
        var taskObj = S.advTasks[reqKey];
        if (taskObj) {
          taskObj.running = false;
          taskObj.abortCtrl = null;
          taskObj.lastElapsed = elapsed;
        }
        if (!isSameProject) return;
        if (res.model_required) {
          return;
        }
        var content = String(res && res.content || "").trim();
        if (!content) {
          if (taskObj) taskObj.error = "模型返回内容为空，请重试或切换模型";
          S.llmStatusKind = "bad";
          S.llmStatusText = featTitle + " 未返回有效内容（耗时 " + elapsed + "s），请重试或切换模型";
          toast(featTitle + "：模型返回内容为空，请重试或切换其他模型", "bad");
          return;
        }
        if (taskObj) taskObj.error = "";
        res.elapsed_sec = elapsed;
        S.advCache[reqKey] = res;
        S.advPanelOpen = true;
        S.llmStatusKind = "ok";
        S.llmStatusText = featTitle + " 已生成，耗时 " + elapsed + "s（结果仅供参考，请人工复核）";
        toast(featTitle + " 生成完成，耗时 " + elapsed + "s");
      }).catch(function (err) {
        if (S.advTasks[reqKey] !== requestTask) return;
        var isSameProject = reqProjectPath === S.projectPath && (reqMcu || "") === (S.mcuOverride || "");
        var elapsed = ((performance.now() - startAt) / 1000).toFixed(1);
        var taskObj = S.advTasks[reqKey];
        if (taskObj) {
          taskObj.running = false;
          taskObj.abortCtrl = null;
          taskObj.lastElapsed = elapsed;
        }
        if (!isSameProject) return;
        if (err && err.name === "AbortError") {
          if (taskObj) taskObj.error = "";
          S.llmStatusKind = "warn";
          S.llmStatusText = "已取消「" + featTitle + "」生成（已耗时 " + elapsed + "s）";
          return;
        }
        var errMsg = (err && err.message) ? err.message : "请求异常";
        if (taskObj) taskObj.error = errMsg;
        S.llmStatusKind = "bad";
        S.llmStatusText = featTitle + " 生成失败（耗时 " + elapsed + "s）：" + errMsg;
        toast(featTitle + " 失败：" + errMsg, "bad");
      }).finally(function () {
        if (S.advTasks[reqKey] !== requestTask) return;
        if (!hasAnyRunningAdvTask()) stopAdvTimer();
        renderCodePage();
      });
    }

    document.addEventListener("click", function (e) {
      if (e.target.closest("[data-dismiss-compiler-hint]")) {
        S.compilerHintDismissed = true;
        renderCompilerHint();
      }
      if (S.llmMenuOpen && !e.target.closest("#llmGenWrap")) {
        S.llmMenuOpen = false;
        renderLlmGenMenu();
      }
      if (S.singleMenuOpen && !e.target.closest("#exportSingleWrap")) {
        S.singleMenuOpen = false;
        renderSingleMenu();
      }
      if (S.packMenuOpen && !e.target.closest("#exportPackWrap")) {
        S.packMenuOpen = false;
        renderPackMenu();
      }
    });

    $("fileList").addEventListener("click", function (e) {
      var srcToggle = e.target.closest("[data-toggle-file-src]");
      if (srcToggle) {
        e.stopPropagation();
        var fid = srcToggle.getAttribute("data-toggle-file-src");
        if (!hasLlmResultForFile(fid)) {
          toast("使用模型生成后可切换（模型）版", "warn");
          return;
        }
        var nextMode = isFileInLlmMode(fid) ? "local" : "llm";
        S.fileViewMode[fid] = nextMode;
        S.file = fid;
        renderCodePage();
        toast(nextMode === "llm" ? ("已切换至模型生成结果（" + getActiveViewLabel(fid) + "）") : "已切回按网表提取的本机数据");
        return;
      }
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
    $("fileList").addEventListener("keydown", function (e) {
      if (e.target.closest("[data-toggle-file-src]")) return;
      if (e.key === "Enter" || e.key === " ") {
        var b = e.target.closest(".file");
        if (b) {
          e.preventDefault();
          S.file = b.getAttribute("data-file");
          renderCodePage();
        }
      }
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
      var cancelBtn = e.target.closest("[data-cancel-adv]");
      if (cancelBtn) {
        cancelAdvancedFeature(cancelBtn.getAttribute("data-cancel-adv"));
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
    $("btnAdvCancel").addEventListener("click", function () {
      var advItem = ADV_FEATURES.find(function (a) { return a.id === S.file; });
      if (advItem) cancelAdvancedFeature(advItem.featureId);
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
    function runBaseLlmGenerate() {
      if (S.llmRunning) return;
      if (!isCheckReadyForLlm()) {
        toast(llmBlockReasonText(), "warn");
        return;
      }
      var targets = getSelectedLlmTargets();
      if (!targets.length) {
        S.llmMenuOpen = true;
        renderLlmGenMenu();
        toast("请至少勾选 1 个要由模型生成的基础文件", "warn");
        return;
      }
      var act = S.modelsState && S.modelsState.active;
      if (!act || !act.id) {
        toast("请先配置并激活一个大模型密钥，再调用模型生成", "warn");
        goPage("model");
        return;
      }
      var modelLabel = String(act.model || act.name || "已配置模型");
      var abortCtrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
      S.llmAbortCtrl = abortCtrl;
      S.llmMenuOpen = false;
      S.llmRunning = true;
      S.llmStatusText = "";
      S.llmStatusKind = "";
      startLlmTimer();
      renderCodePage();
      toast("正在调用 " + modelLabel + " 生成所选 " + targets.length + " 项文件并与网表核对…");
      var seq = S.loadSeq, path = S.projectPath;
      function current() {
        return seq === S.loadSeq && path === S.projectPath && S.llmAbortCtrl === abortCtrl;
      }
      Api.generate(path, S.mcuOverride, false, true, targets, abortCtrl ? abortCtrl.signal : undefined).then(function (genRes) {
        if (!current()) return;
        stopLlmTimer();
        var elapsed = ((performance.now() - S.llmStartAt) / 1000).toFixed(1);
        S.llmLastDuration = elapsed;
        S.ranOnce = true;
        if (genRes.blocked) {
          S.llmGenerateData = genRes;
          S.llmGeneratedKeys = { report: true };
          S.llmConfigVersion = genRes.config_version || "";
          S.fileViewMode = { pins: "local", bringup: "local", report: "llm", trace: "local" };
          S.file = "report";
          S.llmStatusKind = "bad";
          S.llmStatusText = "模型生成未继续（耗时 " + elapsed + "s）：当前工程存在安全阻断，请查看诊断报告";
          toast("当前工程存在安全阻断，请先看「电路体检」修复问题", "bad");
        } else {
          var succeeded = mergeLlmGenerateResult(genRes, targets, modelLabel);
          succeeded.forEach(function (tid) {
            S.fileViewMode[tid] = "llm";
          });
          S.fileViewMode.trace = "llm";
          if (succeeded.length) {
            if (succeeded.indexOf(S.file) === -1) {
              S.file = succeeded[0];
            }
          } else {
            S.file = "trace";
          }
          if (genRes.ok) {
            S.llmStatusKind = "ok";
            S.llmStatusText = succeeded.length + " 项模型结果已生成，耗时 " + elapsed + "s · 未选文件保持本机默认";
            toast(succeeded.length + " 项模型结果生成完成，耗时 " + elapsed + "s");
          } else {
            S.llmStatusKind = "warn";
            S.llmStatusText = "模型已返回（耗时 " + elapsed + "s），部分核对或语法校验未通过，失败项已切回本机结果，可查看日志";
            toast("模型已返回（耗时 " + elapsed + "s），部分校验未通过", "warn");
          }
        }
        S.renderedFile = null;
        renderTop();
      }).catch(function (err) {
        if (!current()) return;
        stopLlmTimer();
        var elapsed = ((performance.now() - S.llmStartAt) / 1000).toFixed(1);
        if (err && err.name === "AbortError") {
          S.llmStatusKind = "warn";
          S.llmStatusText = "已取消本次模型生成（已耗时 " + elapsed + "s）";
          toast("已取消本次模型生成");
          return;
        }
        S.llmStatusKind = "bad";
        S.llmStatusText = "调用模型失败（耗时 " + elapsed + "s）：" + (err.message || "请求异常");
        toast(err.message || "调用模型生成失败", "bad");
      }).finally(function () {
        if (!current()) return;
        stopLlmTimer();
        S.llmAbortCtrl = null;
        S.llmRunning = false;
        renderCodePage();
      });
    }

    $("btnLlmGen").addEventListener("click", runBaseLlmGenerate);
    $("btnLlmConfirmGen").addEventListener("click", runBaseLlmGenerate);
    $("btnLlmCancel").addEventListener("click", function () {
      if (!S.llmRunning) return;
      if (S.llmAbortCtrl) {
        try { S.llmAbortCtrl.abort(); } catch (e) {}
      }
      stopLlmTimer();
      S.llmAbortCtrl = null;
      S.llmRunning = false;
      renderCodePage();
    });
    $("btnLlmGenToggle").addEventListener("click", function (e) {
      e.stopPropagation();
      if (S.llmRunning || !isCheckReadyForLlm()) return;
      S.llmMenuOpen = !S.llmMenuOpen;
      if (S.llmMenuOpen) {
        if (S.singleMenuOpen) { S.singleMenuOpen = false; renderSingleMenu(); }
        if (S.packMenuOpen) { S.packMenuOpen = false; renderPackMenu(); }
      }
      renderLlmGenMenu();
    });
    $("llmGenList").addEventListener("change", function (e) {
      var cb = e.target.closest('input[type="checkbox"][data-llm-target]');
      if (!cb) return;
      S.llmSelectedMap[cb.getAttribute("data-llm-target")] = !!cb.checked;
      renderLlmGenMenu();
    });
    $("btnLlmSelectAll").addEventListener("click", function () {
      LLM_CORE_TARGETS.forEach(function (t) { S.llmSelectedMap[t.id] = true; });
      renderLlmGenMenu();
    });
    $("btnLlmSelectNone").addEventListener("click", function () {
      LLM_CORE_TARGETS.forEach(function (t) { S.llmSelectedMap[t.id] = false; });
      renderLlmGenMenu();
    });

    $("btnToggleCodeView").addEventListener("click", function () {
      if (!hasLlmResultForFile(S.file)) return;
      var nextMode = isFileInLlmMode(S.file) ? "local" : "llm";
      S.fileViewMode[S.file] = nextMode;
      renderCodePage();
      toast(nextMode === "llm" ? ("已切换至模型生成结果（" + getActiveViewLabel(S.file) + "）") : "已切回按网表提取的本机数据");
    });

    $("btnExportSingle").addEventListener("click", function () {
      var items = collectExportableFiles();
      if (!items.length) { toast("当前没有可下载的文件", "warn"); return; }
      var target = items.find(function (it) { return it.id === S.file; }) || items[0];
      S.singleMenuOpen = false;
      renderSingleMenu(items);
      downloadText(target.filename, target.content);
    });

    $("btnExportSingleToggle").addEventListener("click", function (e) {
      e.stopPropagation();
      var items = collectExportableFiles();
      if (!items.length) return;
      S.singleMenuOpen = !S.singleMenuOpen;
      if (S.singleMenuOpen) {
        if (S.llmMenuOpen) { S.llmMenuOpen = false; renderLlmGenMenu(); }
        if (S.packMenuOpen) { S.packMenuOpen = false; renderPackMenu(items); }
      }
      renderSingleMenu(items);
    });

    $("exportSingleList").addEventListener("click", function (e) {
      var itemBtn = e.target.closest("[data-dl-id]");
      if (!itemBtn) return;
      var items = collectExportableFiles();
      var dlId = itemBtn.getAttribute("data-dl-id");
      var target = items.find(function (it) { return it.id === dlId; });
      S.singleMenuOpen = false;
      renderSingleMenu(items);
      if (target) {
        downloadText(target.filename, target.content);
      }
    });

    function runExportSelectedZip() {
      var allItems = collectExportableFiles();
      if (!allItems.length) { toast("当前没有可打包的已生成文件", "warn"); return; }
      var selectedItems = getSelectedPackItems(allItems);
      if (!selectedItems.length) {
        S.packMenuOpen = true;
        renderPackMenu(allItems);
        toast("请至少勾选 1 个要打包的文件", "warn");
        return;
      }
      var boardName = getBoardSlugName();
      var viewLabel = computePackZipLabel(selectedItems);
      var zipName = boardName + "_" + viewLabel + ".zip";
      var btn = $("btnExportZip");
      var confirmBtn = $("btnPackConfirmZip");
      if (btn) btn.disabled = true;
      if (confirmBtn) confirmBtn.disabled = true;
      S.packMenuOpen = false;
      renderPackMenu(allItems);
      Api.exportZip({
        board_name: boardName,
        view_label: viewLabel,
        project_path: S.projectPath || "",
        mcu_designator: S.mcuOverride || null,
        hal_target: S.halTarget || "generic",
        config_version: selectedItems.some(function (it) { return !!it.isLlm; }) ? (S.llmConfigVersion || S.configVersion || "") : (S.configVersion || ""),
        files: selectedItems.map(function (it) {
          return {
            file_id: it.id,
            filename: it.filename,
            content: it.content,
            is_llm: !!it.isLlm,
            config_version: it.configVersion || ""
          };
        })
      }).then(function (blob) {
        downloadBlob(zipName, blob);
        toast("已开始打包下载 " + zipName + "（共 " + selectedItems.length + " 个文件）");
      }).catch(function (err) {
        toast(err.message || "打包下载失败", "bad");
      }).finally(function () {
        renderExportToolbar();
      });
    }

    $("btnExportZip").addEventListener("click", runExportSelectedZip);
    $("btnPackConfirmZip").addEventListener("click", runExportSelectedZip);
    $("btnExportPackToggle").addEventListener("click", function (e) {
      e.stopPropagation();
      var items = collectExportableFiles();
      if (!items.length) return;
      S.packMenuOpen = !S.packMenuOpen;
      if (S.packMenuOpen) {
        if (S.llmMenuOpen) { S.llmMenuOpen = false; renderLlmGenMenu(); }
        if (S.singleMenuOpen) { S.singleMenuOpen = false; renderSingleMenu(items); }
      }
      renderPackMenu(items);
    });
    $("exportPackList").addEventListener("change", function (e) {
      var cb = e.target.closest('input[type="checkbox"][data-pack-id]');
      if (!cb) return;
      S.packSelectedMap[cb.getAttribute("data-pack-id")] = !!cb.checked;
      renderPackMenu();
    });
    $("btnPackSelectAll").addEventListener("click", function () {
      var items = collectExportableFiles();
      items.forEach(function (it) { S.packSelectedMap[it.id] = true; });
      renderPackMenu(items);
    });
    $("btnPackSelectLlm").addEventListener("click", function () {
      var items = collectExportableFiles();
      items.forEach(function (it) { S.packSelectedMap[it.id] = !!it.isLlm; });
      renderPackMenu(items);
    });
    $("btnPackSelectNone").addEventListener("click", function () {
      var items = collectExportableFiles();
      items.forEach(function (it) { S.packSelectedMap[it.id] = false; });
      renderPackMenu(items);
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

    // 改版对比
    $("selV1").addEventListener("change", function () {
      S.v1Path = this.value;
      S.diffData = null;
      S.hlPart = null; S.hlAll = false; S.hlTone = "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      renderDiffPage();
    });
    $("selV2").addEventListener("change", function () {
      S.v2Path = this.value;
      S.diffData = null;
      S.hlPart = null; S.hlAll = false; S.hlTone = "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      renderDiffPage();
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
        applyModels(st); renderModelsPage(); renderTop(); renderCodePage();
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
          applyModels(st); renderModelsPage(); renderTop(); renderCodePage();
          toast("已切换当前生效模型");
        });
        return;
      }
      var dl = e.target.closest("[data-del]");
      if (dl) {
        Api.mutateModels({ action: "delete", id: dl.getAttribute("data-del") }).then(function (st) {
          applyModels(st); renderModelsPage(); renderTop(); renderCodePage();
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
        S.formModels = dedupeModels(m.models || []);
        if (!S.formModels.length && m.default_model) S.formModels = [m.default_model];
        var act = S.modelsState && S.modelsState.active;
        var actChosen = (act && act.id === m.id && act.model) ? act.model : (m.default_model || S.formModels[0] || "");
        S.formSelectedModel = actChosen;
        if (actChosen && S.formModels.indexOf(actChosen) === -1) {
          S.formModels = dedupeModels([actChosen].concat(S.formModels));
        }
        S.discoverModels = [];
        S.discoverOpen = false;
        S.discoverLoading = false;
        S.discoverQuery = "";
        S.discoverSource = "";
        S.discoverMessage = "";
        S.customModelOpen = false;
        if ($("discoverSearch")) $("discoverSearch").value = "";
        if ($("customModelInput")) $("customModelInput").value = "";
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
        renderModelPicker();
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
          applyModels(st); renderModelsPage(); renderTop(); renderCodePage();
          toast("已切换当前生效模型");
        }).catch(function (err) {
          toast(err.message || "切换模型失败", "bad");
        });
      }
    });

    if ($("btnCopyMcp")) {
      $("btnCopyMcp").addEventListener("click", function () {
        var tpl = {
          mcpServers: {
            "pinbridge-eda": {
              command: "<PYTHON_EXECUTABLE>",
              args: ["-B", "-m", "pinbridge_eda", "mcp"],
              env: {
                PYTHONPATH: "<PINBRIDGE_REPO_ROOT>/src",
                PYTHONDONTWRITEBYTECODE: "1"
              }
            }
          }
        };
        var lbl = $("btnCopyMcpLabel");
        copyText(JSON.stringify(tpl, null, 2), "已复制标准 MCP 配置 JSON，可粘贴到兼容 MCP 的 AI 客户端", function () {
          if (lbl) {
            lbl.textContent = "✓ 已复制 MCP";
            setTimeout(function () { lbl.textContent = "复制 MCP"; }, 1600);
          }
        });
      });
    }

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
      if (!b) return;
      var nextMode = b.getAttribute("data-form");
      if (nextMode === S.form) return;
      setFormMode(nextMode);
      S.discoverModels = [];
      S.discoverSource = "";
      S.discoverMessage = "";
      S.discoverQuery = "";
      if ($("discoverSearch")) $("discoverSearch").value = "";
      if (nextMode === "preset") {
        var p = presetMeta($("pProvider").value);
        if (!S.formModels.length && p && p.default_model) {
          S.formModels = [p.default_model];
          S.formSelectedModel = p.default_model;
        }
      }
      renderModelPicker();
      checkFormMismatch();
    });
    $("pProvider").addEventListener("change", function () {
      var p = presetMeta(this.value);
      $("advBase").value = "";
      $("advBase").placeholder = p ? p.base_url : "";
      if (!S.editing) {
        S.formModels = (p && p.default_model) ? [p.default_model] : [];
        S.formSelectedModel = S.formModels[0] || "";
      }
      S.discoverModels = [];
      S.discoverSource = "";
      S.discoverMessage = "";
      S.discoverQuery = "";
      if ($("discoverSearch")) $("discoverSearch").value = "";
      updateSubQuickButtons();
      renderModelPicker();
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

    $("formActiveModel").addEventListener("change", function () {
      S.formSelectedModel = this.value;
      renderDiscoverPanel();
    });

    $("btnDiscoverModels").addEventListener("click", function () {
      if (S.discoverLoading) return;
      var payload = {
        id: S.editing || "",
        kind: S.form
      };
      if (S.form === "preset") {
        payload.preset = $("pProvider").value;
        payload.api_key = $("pKey").value.trim();
        payload.base_url = $("advBase").value.trim();
      } else {
        payload.custom_id = $("cId").value.trim();
        payload.base_url = $("cBase").value.trim();
        payload.protocol = $("cProto").value;
        payload.api_key = $("cKey").value.trim();
      }
      S.discoverLoading = true;
      renderModelPicker();
      Api.discoverModels(payload).then(function (res) {
        if (res.blocked_by_mismatch) {
          S.discoverSource = "blocked";
          S.discoverMessage = res.message || "订阅密钥与按量地址错配，已阻止在线检测";
          S.discoverOpen = false;
          checkFormMismatch();
          toast(S.discoverMessage, "bad");
          return;
        }
        S.discoverModels = dedupeModels(res.models || []);
        S.discoverSource = res.source || "remote";
        S.discoverMessage = res.message || "";
        S.discoverQuery = "";
        if ($("discoverSearch")) $("discoverSearch").value = "";
        if (S.discoverModels.length > 0) {
          S.discoverOpen = true;
          if (!S.formModels.length) {
            S.formModels = [S.discoverModels[0]];
            S.formSelectedModel = S.discoverModels[0];
          }
          toast("检测到 " + S.discoverModels.length + " 个可用模型");
        } else {
          S.discoverOpen = false;
          S.customModelOpen = true;
          toast(S.discoverMessage || "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID", "warn");
        }
      }).catch(function (err) {
        S.discoverSource = "fallback";
        S.discoverMessage = err.message || "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。";
        S.discoverOpen = false;
        S.customModelOpen = true;
        toast(S.discoverMessage, "warn");
      }).finally(function () {
        S.discoverLoading = false;
        renderModelPicker();
        if (S.discoverOpen && $("discoverSearch")) {
          setTimeout(function () { $("discoverSearch").focus(); }, 20);
        }
      });
    });

    $("btnToggleDiscoverPanel").addEventListener("click", function () {
      S.discoverOpen = !S.discoverOpen;
      renderModelPicker();
      if (S.discoverOpen && $("discoverSearch")) {
        setTimeout(function () { $("discoverSearch").focus(); }, 20);
      }
    });

    $("btnCloseDiscover").addEventListener("click", function () {
      S.discoverOpen = false;
      renderModelPicker();
    });

    $("discoverSearch").addEventListener("input", function () {
      S.discoverQuery = this.value;
      renderDiscoverPanel();
    });

    $("btnClearDiscoverSearch").addEventListener("click", function () {
      if ($("discoverSearch")) $("discoverSearch").value = "";
      S.discoverQuery = "";
      renderDiscoverPanel();
      if ($("discoverSearch")) $("discoverSearch").focus();
    });

    $("discoverList").addEventListener("click", function (e) {
      var btn = e.target.closest("[data-pick-toggle]");
      if (!btn) return;
      var mid = btn.getAttribute("data-pick-toggle");
      if (!mid) return;
      var idx = S.formModels.indexOf(mid);
      if (idx === -1) {
        S.formModels = dedupeModels(S.formModels.concat([mid]));
        if (!S.formSelectedModel) S.formSelectedModel = mid;
      } else {
        S.formModels.splice(idx, 1);
        if (S.formSelectedModel === mid) {
          S.formSelectedModel = S.formModels[0] || "";
        }
      }
      renderModelPicker();
    });

    $("btnToggleCustomModel").addEventListener("click", function () {
      S.customModelOpen = !S.customModelOpen;
      renderModelPicker();
      if (S.customModelOpen && $("customModelInput")) {
        setTimeout(function () { $("customModelInput").focus(); }, 20);
      }
    });

    function addCustomModelFromInput() {
      var inp = $("customModelInput");
      var val = String(inp.value || "").trim();
      if (!val) {
        toast("请先输入模型 ID", "warn");
        inp.focus();
        return;
      }
      var exists = S.formModels.indexOf(val) !== -1;
      S.formModels = dedupeModels(S.formModels.concat([val]));
      S.formSelectedModel = val;
      inp.value = "";
      renderModelPicker();
      toast(exists ? ("模型 " + val + " 已在选用列表中，已设为当前使用模型") : ("已添加并选用 " + val));
    }
    $("btnAddCustomModel").addEventListener("click", addCustomModelFromInput);
    $("customModelInput").addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); addCustomModelFromInput(); }
    });

    $("btnCancel").addEventListener("click", function () { resetModelForm(); renderModelsPage(); });
    $("btnSave").addEventListener("click", function () {
      var cleanModels = dedupeModels(S.formModels);
      if (S.formSelectedModel && cleanModels.indexOf(S.formSelectedModel) === -1) {
        cleanModels = dedupeModels(cleanModels.concat([S.formSelectedModel]));
      }
      var payload = {
        action: "save",
        id: S.editing || "",
        kind: S.form,
        retry: $("advRetry").value,
        models: cleanModels,
        selected_model: S.formSelectedModel || (cleanModels[0] || "")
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
        applyModels(res);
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
        if (S.llmMenuOpen) {
          S.llmMenuOpen = false;
          renderLlmGenMenu();
        }
        if (S.singleMenuOpen) {
          S.singleMenuOpen = false;
          renderSingleMenu();
        }
        if (S.packMenuOpen) {
          S.packMenuOpen = false;
          renderPackMenu();
        }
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
    }).then(function (loaded) {
      if (loaded === false) return;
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
