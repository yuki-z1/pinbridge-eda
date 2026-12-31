(function (PB) {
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
    pcbFit: true,
    layPcbZoom: 1,
    layPcbFit: true,
    schSheetIdx: 0,
    schZoom: 1,
    schFit: true,
    schViewToken: null,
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
      PB.toast(okMsg);
      if (onOk) onOk();
    }
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try {
        if (document.execCommand("copy")) done();
        else PB.toast("浏览器拦截了剪贴板访问，请手动复制", "warn");
      }
      catch (e) { PB.toast("浏览器拦截了剪贴板访问，请手动复制", "warn"); }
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
    PB.downloadBlob(name, new Blob([text], { type: "text/plain;charset=utf-8" }));
    PB.toast("已开始下载 " + name);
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
    var incomplete = PB.isIncompleteProject();
    var projName = ana ? PB.projectDisplayName(ana) : (S.projectPath ? S.projectPath.split(/[\\/]/).pop() : "选择工程");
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

  PB.Api = Api;
  PB.S = S;
  PB.DEFAULT_VB = DEFAULT_VB;
  PB.VB_STATE = VB_STATE;
  PB.VB_RAF = VB_RAF;
  PB.LAYOUT_CACHE = LAYOUT_CACHE;
  PB.$ = $;
  PB.esc = esc;
  PB.nowStr = nowStr;
  PB.reduceMotion = reduceMotion;
  PB.toast = toast;
  PB.copyText = copyText;
  PB.downloadBlob = downloadBlob;
  PB.downloadText = downloadText;
  PB.applyTheme = applyTheme;
  PB.isIncompleteProject = isIncompleteProject;
  PB.projectDisplayName = projectDisplayName;
  PB.renderTop = renderTop;
  PB.renderProjectMenu = renderProjectMenu;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI =
  (typeof window !== "undefined" ? window : globalThis).PinBridgeUI || {});
