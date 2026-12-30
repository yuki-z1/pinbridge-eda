(function (PB) {
  "use strict";
  var $ = PB.$, S = PB.S, Api = PB.Api;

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
    PB.resetPcbView();
    PB.renderTop();
    PB.renderCheckPage();
    PB.renderCodePage();
    if (S.page === "layout") PB.renderLayoutPage();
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
    PB.resetReportPanel();
    PB.resetGatePage();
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
    PB.stopLlmTimer();
    PB.stopAdvTimer();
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
    if (PB.HAL_FILES.some(function (hf) { return hf.id === S.file; })) {
      S.file = "pins";
    }
    clearProjectResults();
    return Api.analyze(path, mcu, false, null).then(function (anaRes) {
      if (!current()) return false;
      S.analyzeData = anaRes;
      PB.refreshConvergence();
      PB.refreshGatePage();
      S.pinReviewDraft = {};
      var prSum = anaRes.pin_review && anaRes.pin_review.summary;
      if (prSum && (prSum.changed_reconfirm_count > 0 || prSum.unknown_polarity_count > 0)) {
        S.pinReviewOpen = true;
      }
      PB.resetPcbView();
      S.recentProjects = anaRes.recent_projects || S.recentProjects;
      S.locatePart = null;
      S.locateId = null;
      S.layData = null;
      S.layOpen = {};
      S.lastCheck = PB.nowStr();
      if (anaRes.live_fallback_hint) PB.toast(anaRes.live_fallback_hint, "warn");
      if (anaRes.analysis && anaRes.analysis.resolved_from_subdir) {
        PB.toast("检测到传入子目录，已自动定位到工程根目录");
      }
      if (mcu) PB.toast("已切换主控为 " + mcu);
      var incomplete = PB.isIncompleteProject();
      if (incomplete) {
        S.generateData = null;
        S.projectLoading = false;
        S.checkDone = false;
        PB.renderTop(); PB.renderCheckPage(); PB.renderCodePage();
        if (S.page === "layout" && S.layOn) PB.refreshLayoutCheck();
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
        PB.renderTop(); PB.renderCheckPage(); PB.renderCodePage();
        if (S.page === "layout" && S.layOn) PB.refreshLayoutCheck();
      });
    }).catch(function (err) {
      if (!current()) return false;
      S.projectLoading = false;
      clearProjectResults();
      PB.toast(err.message || "读取工程失败", "bad");
    });
  }

  var RUN_STEPS = ["读取工程", "识别主控", "核对引脚", "编译检查"];
  function runCheckAnimated() {
    if (S.running || S.projectLoading || !S.projectPath || PB.isIncompleteProject()) return;
    var path = S.projectPath, seq = S.loadSeq, reqId = ++S.checkSeq;
    function current() {
      return S.running && reqId === S.checkSeq && seq === S.loadSeq && path === S.projectPath;
    }
    var finished = false;
    S.running = true;
    S.checkDone = false;
    S.renderedFile = null;
    PB.renderCodePage();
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
      PB.refreshConvergence();
      PB.refreshGatePage();
      PB.resetPcbView();
      S.generateData = pair[1];
      S.configVersion = (pair[1] && pair[1].config_version) || "";
      S.recentProjects = pair[0].recent_projects || S.recentProjects;
      S.lastCheck = PB.nowStr();
      S.ranOnce = true;
      setTimeout(function () {
        if (!current()) return;
        finished = true;
        btn.innerHTML = "✓ 体检完成";
        Array.prototype.forEach.call(segs, function (s) { s.classList.add("done"); });
        setTimeout(function () {
          if (!current()) return;
          S.running = false;
          S.checkDone = !PB.isIncompleteProject();
          S.renderedFile = null;
          bar.classList.remove("on");
          PB.renderTop(); PB.renderCheckPage(); PB.renderCodePage();
          var ana = S.analyzeData.analysis;
          PB.toast("体检完成 · " + ana.component_count + " 器件 / " + ana.net_count + " 网络");
        }, 450);
      }, 650);
    }).catch(function (err) {
      if (!current()) return;
      S.running = false;
      S.checkDone = false;
      bar.classList.remove("on");
      PB.renderTop();
      PB.renderCodePage();
      PB.toast(err.message || "体检执行失败", "bad");
    });
  }

  function refreshLayoutCheck() {
    if (!S.projectPath || !S.layOn || S.projectLoading || !S.analyzeData) return;
    var seq = S.loadSeq, layReq = ++S.layoutSeq;
    var path = S.projectPath, kind = S.layKind;
    S.layData = null;
    PB.renderLayoutPage();
    return Api.layoutCheck(path, kind).then(function (res) {
      if (layReq !== S.layoutSeq || seq !== S.loadSeq || path !== S.projectPath || kind !== S.layKind) return false;
      S.layData = res;
      PB.renderLayoutPage();
      return res;
    }).catch(function (err) {
      if (layReq !== S.layoutSeq || seq !== S.loadSeq || path !== S.projectPath || kind !== S.layKind) return false;
      PB.toast(err.message || "图面扫描失败", "bad");
      return false;
    });
  }

  function runDiffNow() {
    if (!S.v1Path || !S.v2Path) { PB.toast("请先选择 V1 与 V2 工程", "warn"); return Promise.resolve(null); }
    var v1 = S.v1Path, v2 = S.v2Path, reqId = ++S.diffSeq;
    return Api.diff(v1, v2, false, null).then(function (res) {
      if (reqId !== S.diffSeq || v1 !== S.v1Path || v2 !== S.v2Path) return null;
      S.diffData = res;
      S.hlPart = null; S.hlAll = false; S.hlTone = "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      PB.renderDiffPage();
      PB.toast("改版对比完成");
      return res;
    }).catch(function (err) {
      if (reqId !== S.diffSeq || v1 !== S.v1Path || v2 !== S.v2Path) return null;
      PB.toast(err.message || "改版对比失败", "bad");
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
    PB.renderTop();
    if (page === "diff") PB.renderDiffPage();
    if (page === "layout" && S.layOn && S.projectPath) PB.refreshLayoutCheck();
    if (page === "model") PB.renderModelsPage();
    if (page === "gate") PB.refreshGatePage();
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
      if (S.page === "model") PB.renderModelsPage();
      else {
        PB.renderPcbLayoutPanel();
        if (S.page === "layout") PB.renderLayoutPage();
      }
      PB.renderCodePage();
    }
    PB.renderTop();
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
          PB.toast(eda.message || "已刷新嘉立创连接状态", eda.connected ? undefined : "warn");
        }
      }
    }).catch(function () {
      if (poll === S.statusSeq && showToast) PB.toast("刷新连接状态失败", "bad");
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
      PB.renderDiffSelectors();
      S.diffData = null;
      S.hlPart = null; S.hlAll = false; S.hlTone = "warn";
      $("btnHlAll").textContent = "画布高亮改动";
      PB.renderDiffPage();
      return;
    }
    S.mcuOverride = null;
    PB.loadProject(clean, null).then(function (loaded) { if (loaded !== false) PB.goPage("check"); });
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
          PB.updateSyncButton();
        }
        if (!opts.silentOffline) {
          PB.toast(res.message || "已在工作台画布预览中完成定位", "warn");
        }
        return res;
      }
      if (btn) {
        btn.disabled = false;
        if (res && res.ok) {
          btn.classList.add("ok");
          btn.innerHTML = "✓ 已跳转定位";
        } else {
          PB.updateSyncButton();
        }
      }
      if (res && res.message) {
        PB.toast(res.message, res.ok ? undefined : "warn");
      }
      var poll = ++S.statusSeq;
      Api.getStatus(false).then(function (st) {
        if (poll !== S.statusSeq || seq !== S.loadSeq) return;
        if (st && st.ok) {
          applyStatus(st);
          PB.updateSyncButton();
        }
      }).catch(function () {});
      if (res && res.ok) {
        S.syncTimerId = setTimeout(function () {
          S.syncTimerId = null;
          PB.updateSyncButton();
        }, 1200);
      }
      return res;
    }).catch(function (err) {
      if (seq !== S.loadSeq) return null;
      S.syncing = false;
      if (btn) {
        btn.disabled = false;
        PB.updateSyncButton();
      }
      PB.toast(err.message || "画布同步失败", "warn");
      return null;
    });
  }

  /* =========================================================
   * 12. 事件绑定
   * ========================================================= */
  function bindEvents() {
    $("nav").addEventListener("click", function (e) {
      var b = e.target.closest(".nav-item");
      if (b) PB.goPage(b.getAttribute("data-page"));
    });

    $("themeBtn").addEventListener("click", function () {
      PB.applyTheme(S.theme === "dark" ? "light" : "dark", true);
    });

    $("modelChip").addEventListener("click", function () {
      PB.goPage("model");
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
      PB.refreshEdaStatus(true);
    });
    window.addEventListener("focus", function () { PB.refreshEdaStatus(false); });
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) PB.refreshEdaStatus(false);
    });

    $("btnRun").addEventListener("click", function () { return PB.runCheckAnimated(); });

    $("projBtn").addEventListener("click", function (e) {
      e.stopPropagation();
      PB.renderProjectMenu();
      $("projMenu").classList.toggle("open");
    });
    $("projMenu").addEventListener("click", function (e) {
      var b = e.target.closest("[data-pick-path]");
      if (!b) return;
      var p = b.getAttribute("data-pick-path");
      $("projMenu").classList.remove("open");
      if (p === "__open__") PB.openPathModal("main");
      else {
        S.mcuOverride = null;
        PB.loadProject(p, null);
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
        PB.toast("请在弹出的系统选择框中挑选工程目录…");
      }
      Api.pickProject(mode).then(function (res) {
        if (res.dialog_unavailable) {
          if (!$("pathModal").classList.contains("open")) PB.openPathModal(pickTarget);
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
          PB.toast(err.message || "打开系统选择框失败", "bad");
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
        PB.copyText(JSON.stringify(tpl, null, 2), "已复制标准 MCP 配置 JSON，可粘贴到兼容 MCP 的 AI 客户端", function () {
          if (lbl) {
            lbl.textContent = "✓ 已复制 MCP";
            setTimeout(function () { lbl.textContent = "复制 MCP"; }, 1600);
          }
        });
      });
    }

    PB.bindCheckEvents();
    PB.bindCodeEvents();
    PB.bindDiffLayoutEvents();
    PB.bindModelEvents();

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        $("projMenu").classList.remove("open");
        if (S.llmMenuOpen) {
          S.llmMenuOpen = false;
          PB.renderLlmGenMenu();
        }
        if (S.singleMenuOpen) {
          S.singleMenuOpen = false;
          PB.renderSingleMenu();
        }
        if (S.packMenuOpen) {
          S.packMenuOpen = false;
          PB.renderPackMenu();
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
    PB.applyTheme((qTheme === "dark" || qTheme === "light") ? qTheme : (savedTheme === "dark" ? "dark" : "light"), false);

    PB.bindEvents();
    PB.bindReportEvents();
    PB.bindGateEvents();

    Promise.all([Api.getStatus(), Api.getModels()]).then(function (pair) {
      var st = pair[0], ms = pair[1];
      S.status = st;
      S.examples = st.examples || [];
      S.recentProjects = st.recent_projects || [];
      S.modelsState = ms;
      PB.renderModelsPage();
      PB.resetModelForm();
      PB.renderTop();
      PB.renderCompilerHint();
      PB.renderDiffSelectors();

      var initPath = qp.get("project");
      if (!initPath) {
        initPath = (S.recentProjects[0] && S.recentProjects[0].path) || (S.examples[0] && S.examples[0].path) || "";
      }
      return PB.loadProject(initPath, null);
    }).then(function (loaded) {
      if (loaded === false) return;
      var hash = (window.location.hash || "").replace(/^#/, "");
      if (hash === "trace") {
        S.file = "trace";
        PB.goPage("code");
        PB.renderCodePage();
      } else if (/^(check|code|diff|layout|model|gate)$/.test(hash)) {
        PB.goPage(hash);
      }
    }).catch(function (err) {
      PB.toast(err.message || "连接本地后端失败", "bad");
    });
  }

  PB.loadProject = loadProject;
  PB.runCheckAnimated = runCheckAnimated;
  PB.refreshLayoutCheck = refreshLayoutCheck;
  PB.runDiffNow = runDiffNow;
  PB.goPage = goPage;
  PB.applyModels = applyModels;
  PB.refreshEdaStatus = refreshEdaStatus;
  PB.openPathModal = openPathModal;
  PB.syncToEda = syncToEda;
  PB.bindEvents = bindEvents;

  init();
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);
