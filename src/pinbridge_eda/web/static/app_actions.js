(function (PB) {
  "use strict";
  var $ = PB.$, esc = PB.esc, S = PB.S, Api = PB.Api;

  // 代码与报告页的导出、生成计时和交互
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
    PB.getActiveCoreFiles().forEach(function (f) {
      var isHal = PB.HAL_FILES.some(function (hf) { return hf.id === f.id; });
      var usingLlm = !isHal && PB.isFileInLlmMode(f.id);
      var bundle = usingLlm ? S.llmGenerateData : S.generateData;
      var art = (bundle && bundle.artifacts) || {};
      var content = art[f.key];
      if (content) {
        var mod = usingLlm ? PB.getBundleModelName(bundle, f.id) : "";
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
          badgeText: usingLlm ? ("模型" + (mod ? (" · " + PB.shortModelLabel(mod)) : "")) : "本机数据"
        });
      }
    });
    PB.ADV_FEATURES.forEach(function (a) {
      var cached = S.advCache[PB.advCacheKey(a.featureId)];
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
          badgeText: "模型" + (amod ? (" · " + PB.shortModelLabel(amod)) : "")
        });
      }
    });
    return list;
  }

  function renderSingleMenu(allItems) {
    var items = allItems || PB.collectExportableFiles();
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
    var items = allItems || PB.collectExportableFiles();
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
    var items = allItems || PB.collectExportableFiles();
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
    var ready = PB.isCheckReadyForLlm();
    var act = S.modelsState && S.modelsState.active;
    var hasModel = !!(act && act.id && act.model);
    var selectedTargets = PB.getSelectedLlmTargets();
    var totalTargets = PB.LLM_CORE_TARGETS.length;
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
        llmBtn.title = PB.llmBlockReasonText();
      } else if (!hasModel) {
        llmBtn.title = "尚未配置大模型密钥 · 点击前往「模型设置」";
      } else {
        llmBtn.title = "调用当前生效模型 " + act.model + " 生成已选基础文件并通过引脚网表核对";
      }
    }

    if (togBtn) {
      togBtn.disabled = cannotRun;
      togBtn.setAttribute("aria-expanded", S.llmMenuOpen && !cannotRun ? "true" : "false");
      togBtn.title = ready ? "自定义勾选要由模型生成的基础文件" : PB.llmBlockReasonText();
    }
    if (menuEl) {
      menuEl.classList.toggle("hidden", !S.llmMenuOpen || cannotRun);
    }
    if (listEl) {
      listEl.innerHTML = PB.LLM_CORE_TARGETS.map(function (t) {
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
    PB.renderLlmGenMenu();

    var items = PB.collectExportableFiles();
    PB.renderSingleMenu(items);
    PB.renderPackMenu(items);

    var statusBar = $("llmStatusBar");
    var generatedCount = PB.LLM_CORE_TARGETS.filter(function (t) { return !!S.llmGeneratedKeys[t.id]; }).length;
    if (statusBar) {
      if (S.llmStatusText) {
        statusBar.className = "llm-status-bar" + (S.llmStatusKind ? (" " + S.llmStatusKind) : "");
        statusBar.textContent = S.llmStatusText;
      } else if (S.llmGenerateData && generatedCount > 0) {
        statusBar.className = "llm-status-bar";
        if (PB.isFileInLlmMode(S.file)) {
          statusBar.textContent = "当前正在查看大模型生成结果（" + PB.getActiveViewLabel(S.file) + "）"
            + (S.llmLastDuration ? ("，最近生成耗时 " + S.llmLastDuration + "s") : "");
        } else if (PB.hasLlmResultForFile(S.file)) {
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
    PB.stopLlmTimer();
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
    if (!PB.hasAnyRunningAdvTask()) {
      PB.stopAdvTimer();
      return;
    }
    var activeAdv = PB.ADV_FEATURES.find(function (a) { return a.id === S.file; });
    if (activeAdv) {
      var curTask = PB.getAdvTask(PB.advCacheKey(activeAdv.featureId));
      if (curTask && curTask.running && curTask.startAt) {
        var curElapsed = ((performance.now() - curTask.startAt) / 1000).toFixed(1);
        var text = "模型生成中… 已耗时 " + curElapsed + "s";
        var t1 = $("advGenTimerText");
        if (t1) t1.textContent = text;
        var t2 = $("advGuideTimerText");
        if (t2) t2.textContent = text;
      }
    }
    PB.ADV_FEATURES.forEach(function (a) {
      var tk = PB.getAdvTask(PB.advCacheKey(a.featureId));
      var badge = document.querySelector('[data-adv-badge="' + a.featureId + '"]');
      if (badge && tk && tk.running && tk.startAt) {
        var el = ((performance.now() - tk.startAt) / 1000).toFixed(1);
        badge.textContent = "生成中 " + el + "s";
      }
    });
  }

  function ensureAdvTimer() {
    if (!S.advTickTimerId && PB.hasAnyRunningAdvTask()) {
      S.advTickTimerId = setInterval(updateAdvTimersOnly, 100);
    }
  }

  function stopAdvTimer() {
    if (S.advTickTimerId) {
      clearInterval(S.advTickTimerId);
      S.advTickTimerId = null;
    }
  }

  function bindCodeEvents() {
    if ($("halTargetSel")) {
      $("halTargetSel").addEventListener("change", function () {
        ++S.overrideGenSeq;
        var prevHal = S.halTarget || "generic";
        S.halTarget = this.value || "generic";
        var reqId = ++S.halSeq, reqLoadSeq = S.loadSeq, reqPath = S.projectPath, reqConfigVersion = S.configVersion;
        var staleMsg = "HAL 目标已变更，旧 AI 生成代码已失效，如需 AI 版本请重新生成";
        if (!S.projectPath || PB.isIncompleteProject() || S.running) {
          S.halSwitching = false;
          if (PB.invalidateLlmArtifacts(staleMsg)) {
            PB.renderCodePage();
            PB.toast(staleMsg, "warn");
          }
          return;
        }
        var invalidated = PB.invalidateLlmArtifacts(staleMsg);
        S.halSwitching = true;
        PB.renderCodePage();
        Api.generate(S.projectPath, S.mcuOverride, false, false).then(function (genRes) {
          if (reqId !== S.halSeq || reqLoadSeq !== S.loadSeq || reqPath !== S.projectPath || reqConfigVersion !== S.configVersion) return;
          S.halSwitching = false;
          S.generateData = genRes;
          S.configVersion = genRes.config_version || "";
          var activeList = PB.getActiveCoreFiles();
          if (!activeList.some(function (f) { return f.id === S.file; })) {
            S.file = "pins";
          }
          S.renderedFile = null;
          PB.renderCheckPage();
          PB.renderCodePage();
          var halMsgMap = {
            stm32: "已生成 STM32 HAL 适配层骨架",
            stc51: "已生成 STC51 (8051/SDCC) HAL 适配层",
            esp32: "已生成 ESP32 适配骨架（纯输入脚硬禁输出，需接入 ESP-IDF 工具链编译）",
            ch32: "已生成 CH32 适配骨架（自动去重端口时钟，需接入 WCH SDK 工具链编译）"
          };
          var baseMsg = halMsgMap[S.halTarget] || "已切换回通用 HAL 模板";
          if (genRes.preserved_user_hal_files && genRes.preserved_user_hal_files.length) {
            PB.toast("已保留手工修改的 HAL 文件，新模板另存为: " + genRes.preserved_user_hal_files.join(", "), "warn");
          } else if (invalidated || genRes.ai_cache_invalidated) {
            PB.toast(baseMsg + "；旧 AI 生成代码已失效，如需 AI 版本请重新生成", "warn");
          } else {
            PB.toast(baseMsg);
          }
        }).catch(function (err) {
          if (reqId !== S.halSeq || reqLoadSeq !== S.loadSeq || reqPath !== S.projectPath || reqConfigVersion !== S.configVersion) return;
          S.halSwitching = false;
          S.halTarget = prevHal;
          if ($("halTargetSel")) $("halTargetSel").value = prevHal;
          PB.renderCodePage();
          PB.toast(err.message || "切换 HAL 目标失败", "bad");
        });
      });
    }

    function cancelAdvancedFeature(featureId) {
      var reqKey = PB.advCacheKey(featureId);
      var tk = PB.getAdvTask(reqKey);
      if (!tk || !tk.running) return;
      if (tk.abortCtrl) {
        try { tk.abortCtrl.abort(); } catch (e) {}
      }
      tk.running = false;
      tk.abortCtrl = null;
      tk.error = "";
      if (!PB.hasAnyRunningAdvTask()) PB.stopAdvTimer();
      PB.renderCodePage();
      PB.toast("已取消「" + tk.title + "」生成");
    }

    // 代码与报告
    function triggerAdvancedFeature(featureId) {
      if (!PB.isCheckReadyForLlm()) {
        PB.toast(PB.llmBlockReasonText(), "warn");
        return;
      }
      var act = S.modelsState && S.modelsState.active;
      if (!act || !act.id) {
        PB.toast("尚未配置大模型密钥，请前往「模型设置」或直接向 Agent 索要", "warn");
        return;
      }
      var reqProjectPath = S.projectPath;
      var reqMcu = S.mcuOverride || null;
      var reqKey = PB.advCacheKey(featureId);
      var existingTask = PB.getAdvTask(reqKey);
      if (existingTask && existingTask.running) {
        PB.toast("「" + existingTask.title + "」正在生成中，无需重复触发", "warn");
        return;
      }
      var featMeta = PB.ADV_FEATURES.find(function (a) { return a.featureId === featureId; });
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
      PB.renderCodePage();
      PB.toast("正在独立调用 " + (act.model || act.name) + " 生成「" + featTitle + "」…");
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
          PB.toast(featTitle + "：模型返回内容为空，请重试或切换其他模型", "bad");
          return;
        }
        if (taskObj) taskObj.error = "";
        res.elapsed_sec = elapsed;
        S.advCache[reqKey] = res;
        S.advPanelOpen = true;
        S.llmStatusKind = "ok";
        S.llmStatusText = featTitle + " 已生成，耗时 " + elapsed + "s（结果仅供参考，请人工复核）";
        PB.toast(featTitle + " 生成完成，耗时 " + elapsed + "s");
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
        PB.toast(featTitle + " 失败：" + errMsg, "bad");
      }).finally(function () {
        if (S.advTasks[reqKey] !== requestTask) return;
        if (!PB.hasAnyRunningAdvTask()) PB.stopAdvTimer();
        PB.renderCodePage();
      });
    }

    document.addEventListener("click", function (e) {
      if (e.target.closest("[data-dismiss-compiler-hint]")) {
        S.compilerHintDismissed = true;
        PB.renderCompilerHint();
      }
      if (S.llmMenuOpen && !e.target.closest("#llmGenWrap")) {
        S.llmMenuOpen = false;
        PB.renderLlmGenMenu();
      }
      if (S.singleMenuOpen && !e.target.closest("#exportSingleWrap")) {
        S.singleMenuOpen = false;
        PB.renderSingleMenu();
      }
      if (S.packMenuOpen && !e.target.closest("#exportPackWrap")) {
        S.packMenuOpen = false;
        PB.renderPackMenu();
      }
    });

    $("fileList").addEventListener("click", function (e) {
      var srcToggle = e.target.closest("[data-toggle-file-src]");
      if (srcToggle) {
        e.stopPropagation();
        var fid = srcToggle.getAttribute("data-toggle-file-src");
        if (!PB.hasLlmResultForFile(fid)) {
          PB.toast("使用模型生成后可切换（模型）版", "warn");
          return;
        }
        var nextMode = PB.isFileInLlmMode(fid) ? "local" : "llm";
        S.fileViewMode[fid] = nextMode;
        S.file = fid;
        PB.renderCodePage();
        PB.toast(nextMode === "llm" ? ("已切换至模型生成结果（" + PB.getActiveViewLabel(fid) + "）") : "已切回按网表提取的本机数据");
        return;
      }
      var tog = e.target.closest("#advGroupToggle");
      if (tog) {
        S.advPanelOpen = !S.advPanelOpen;
        PB.renderCodePage();
        return;
      }
      var b = e.target.closest(".file");
      if (!b) return;
      S.file = b.getAttribute("data-file");
      PB.renderCodePage();
    });
    $("fileList").addEventListener("keydown", function (e) {
      if (e.target.closest("[data-toggle-file-src]")) return;
      if (e.key === "Enter" || e.key === " ") {
        var b = e.target.closest(".file");
        if (b) {
          e.preventDefault();
          S.file = b.getAttribute("data-file");
          PB.renderCodePage();
        }
      }
    });
    $("advGuideView").addEventListener("click", function (e) {
      if (e.target.closest("[data-go-model]")) {
        PB.goPage("model");
        return;
      }
      if (e.target.closest("[data-back-core]")) {
        S.file = "pins";
        PB.renderCodePage();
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
      var advItem = PB.ADV_FEATURES.find(function (a) { return a.id === S.file; });
      if (advItem) triggerAdvancedFeature(advItem.featureId);
    });
    $("btnAdvCancel").addEventListener("click", function () {
      var advItem = PB.ADV_FEATURES.find(function (a) { return a.id === S.file; });
      if (advItem) cancelAdvancedFeature(advItem.featureId);
    });
    $("traceSeg").addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      S.traceMode = b.getAttribute("data-tmode");
      PB.renderCodePage();
    });
    $("traceView").addEventListener("click", function (e) {
      var b = e.target.closest("[data-jump]");
      if (b) PB.goPage(b.getAttribute("data-jump"));
    });
    function runBaseLlmGenerate() {
      if (S.llmRunning) return;
      if (!PB.isCheckReadyForLlm()) {
        PB.toast(PB.llmBlockReasonText(), "warn");
        return;
      }
      var targets = PB.getSelectedLlmTargets();
      if (!targets.length) {
        S.llmMenuOpen = true;
        PB.renderLlmGenMenu();
        PB.toast("请至少勾选 1 个要由模型生成的基础文件", "warn");
        return;
      }
      var act = S.modelsState && S.modelsState.active;
      if (!act || !act.id) {
        PB.toast("请先配置并激活一个大模型密钥，再调用模型生成", "warn");
        PB.goPage("model");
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
      PB.renderCodePage();
      PB.toast("正在调用 " + modelLabel + " 生成所选 " + targets.length + " 项文件并与网表核对…");
      var seq = S.loadSeq, path = S.projectPath;
      function current() {
        return seq === S.loadSeq && path === S.projectPath && S.llmAbortCtrl === abortCtrl;
      }
      Api.generate(path, S.mcuOverride, false, true, targets, abortCtrl ? abortCtrl.signal : undefined).then(function (genRes) {
        if (!current()) return;
        PB.stopLlmTimer();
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
          PB.toast("当前工程存在安全阻断，请先看「电路体检」修复问题", "bad");
        } else {
          var succeeded = PB.mergeLlmGenerateResult(genRes, targets, modelLabel);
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
            PB.toast(succeeded.length + " 项模型结果生成完成，耗时 " + elapsed + "s");
          } else {
            S.llmStatusKind = "warn";
            S.llmStatusText = "模型已返回（耗时 " + elapsed + "s），部分核对或语法校验未通过，失败项已切回本机结果，可查看日志";
            PB.toast("模型已返回（耗时 " + elapsed + "s），部分校验未通过", "warn");
          }
        }
        S.renderedFile = null;
        PB.renderTop();
      }).catch(function (err) {
        if (!current()) return;
        PB.stopLlmTimer();
        var elapsed = ((performance.now() - S.llmStartAt) / 1000).toFixed(1);
        if (err && err.name === "AbortError") {
          S.llmStatusKind = "warn";
          S.llmStatusText = "已取消本次模型生成（已耗时 " + elapsed + "s）";
          PB.toast("已取消本次模型生成");
          return;
        }
        S.llmStatusKind = "bad";
        S.llmStatusText = "调用模型失败（耗时 " + elapsed + "s）：" + (err.message || "请求异常");
        PB.toast(err.message || "调用模型生成失败", "bad");
      }).finally(function () {
        if (!current()) return;
        PB.stopLlmTimer();
        S.llmAbortCtrl = null;
        S.llmRunning = false;
        PB.renderCodePage();
      });
    }

    $("btnLlmGen").addEventListener("click", runBaseLlmGenerate);
    $("btnLlmConfirmGen").addEventListener("click", runBaseLlmGenerate);
    $("btnLlmCancel").addEventListener("click", function () {
      if (!S.llmRunning) return;
      if (S.llmAbortCtrl) {
        try { S.llmAbortCtrl.abort(); } catch (e) {}
      }
      PB.stopLlmTimer();
      S.llmAbortCtrl = null;
      S.llmRunning = false;
      PB.renderCodePage();
    });
    $("btnLlmGenToggle").addEventListener("click", function (e) {
      e.stopPropagation();
      if (S.llmRunning || !PB.isCheckReadyForLlm()) return;
      S.llmMenuOpen = !S.llmMenuOpen;
      if (S.llmMenuOpen) {
        if (S.singleMenuOpen) { S.singleMenuOpen = false; PB.renderSingleMenu(); }
        if (S.packMenuOpen) { S.packMenuOpen = false; PB.renderPackMenu(); }
      }
      PB.renderLlmGenMenu();
    });
    $("llmGenList").addEventListener("change", function (e) {
      var cb = e.target.closest('input[type="checkbox"][data-llm-target]');
      if (!cb) return;
      S.llmSelectedMap[cb.getAttribute("data-llm-target")] = !!cb.checked;
      PB.renderLlmGenMenu();
    });
    $("btnLlmSelectAll").addEventListener("click", function () {
      PB.LLM_CORE_TARGETS.forEach(function (t) { S.llmSelectedMap[t.id] = true; });
      PB.renderLlmGenMenu();
    });
    $("btnLlmSelectNone").addEventListener("click", function () {
      PB.LLM_CORE_TARGETS.forEach(function (t) { S.llmSelectedMap[t.id] = false; });
      PB.renderLlmGenMenu();
    });

    $("btnToggleCodeView").addEventListener("click", function () {
      if (!PB.hasLlmResultForFile(S.file)) return;
      var nextMode = PB.isFileInLlmMode(S.file) ? "local" : "llm";
      S.fileViewMode[S.file] = nextMode;
      PB.renderCodePage();
      PB.toast(nextMode === "llm" ? ("已切换至模型生成结果（" + PB.getActiveViewLabel(S.file) + "）") : "已切回按网表提取的本机数据");
    });

    $("btnExportSingle").addEventListener("click", function () {
      var items = PB.collectExportableFiles();
      if (!items.length) { PB.toast("当前没有可下载的文件", "warn"); return; }
      var target = items.find(function (it) { return it.id === S.file; }) || items[0];
      S.singleMenuOpen = false;
      PB.renderSingleMenu(items);
      PB.downloadText(target.filename, target.content);
    });

    $("btnExportSingleToggle").addEventListener("click", function (e) {
      e.stopPropagation();
      var items = PB.collectExportableFiles();
      if (!items.length) return;
      S.singleMenuOpen = !S.singleMenuOpen;
      if (S.singleMenuOpen) {
        if (S.llmMenuOpen) { S.llmMenuOpen = false; PB.renderLlmGenMenu(); }
        if (S.packMenuOpen) { S.packMenuOpen = false; PB.renderPackMenu(items); }
      }
      PB.renderSingleMenu(items);
    });

    $("exportSingleList").addEventListener("click", function (e) {
      var itemBtn = e.target.closest("[data-dl-id]");
      if (!itemBtn) return;
      var items = PB.collectExportableFiles();
      var dlId = itemBtn.getAttribute("data-dl-id");
      var target = items.find(function (it) { return it.id === dlId; });
      S.singleMenuOpen = false;
      PB.renderSingleMenu(items);
      if (target) {
        PB.downloadText(target.filename, target.content);
      }
    });

    function runExportSelectedZip() {
      var allItems = PB.collectExportableFiles();
      if (!allItems.length) { PB.toast("当前没有可打包的已生成文件", "warn"); return; }
      var selectedItems = getSelectedPackItems(allItems);
      if (!selectedItems.length) {
        S.packMenuOpen = true;
        PB.renderPackMenu(allItems);
        PB.toast("请至少勾选 1 个要打包的文件", "warn");
        return;
      }
      var boardName = PB.getBoardSlugName();
      var viewLabel = PB.computePackZipLabel(selectedItems);
      var zipName = boardName + "_" + viewLabel + ".zip";
      var btn = $("btnExportZip");
      var confirmBtn = $("btnPackConfirmZip");
      if (btn) btn.disabled = true;
      if (confirmBtn) confirmBtn.disabled = true;
      S.packMenuOpen = false;
      PB.renderPackMenu(allItems);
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
        PB.downloadBlob(zipName, blob);
        PB.toast("已开始打包下载 " + zipName + "（共 " + selectedItems.length + " 个文件）");
      }).catch(function (err) {
        PB.toast(err.message || "打包下载失败", "bad");
      }).finally(function () {
        PB.renderExportToolbar();
      });
    }

    $("btnExportZip").addEventListener("click", runExportSelectedZip);
    $("btnPackConfirmZip").addEventListener("click", runExportSelectedZip);
    $("btnExportPackToggle").addEventListener("click", function (e) {
      e.stopPropagation();
      var items = PB.collectExportableFiles();
      if (!items.length) return;
      S.packMenuOpen = !S.packMenuOpen;
      if (S.packMenuOpen) {
        if (S.llmMenuOpen) { S.llmMenuOpen = false; PB.renderLlmGenMenu(); }
        if (S.singleMenuOpen) { S.singleMenuOpen = false; PB.renderSingleMenu(items); }
      }
      PB.renderPackMenu(items);
    });
    $("exportPackList").addEventListener("change", function (e) {
      var cb = e.target.closest('input[type="checkbox"][data-pack-id]');
      if (!cb) return;
      S.packSelectedMap[cb.getAttribute("data-pack-id")] = !!cb.checked;
      PB.renderPackMenu();
    });
    $("btnPackSelectAll").addEventListener("click", function () {
      var items = PB.collectExportableFiles();
      items.forEach(function (it) { S.packSelectedMap[it.id] = true; });
      PB.renderPackMenu(items);
    });
    $("btnPackSelectLlm").addEventListener("click", function () {
      var items = PB.collectExportableFiles();
      items.forEach(function (it) { S.packSelectedMap[it.id] = !!it.isLlm; });
      PB.renderPackMenu(items);
    });
    $("btnPackSelectNone").addEventListener("click", function () {
      var items = PB.collectExportableFiles();
      items.forEach(function (it) { S.packSelectedMap[it.id] = false; });
      PB.renderPackMenu(items);
    });

    $("btnCopy").addEventListener("click", function () {
      var raw = $("codeBox").dataset.raw;
      if (!raw) { PB.toast("当前没有可复制的内容", "warn"); return; }
      var fname = $("fName").dataset.filename || $("fName").textContent;
      PB.copyText(raw, "已复制 " + fname, function () {
        var pre = $("codeBox");
        pre.classList.remove("flash"); void pre.offsetWidth; pre.classList.add("flash");
        setTimeout(function () { pre.classList.remove("flash"); }, 600);
      });
    });
  }

  PB.collectExportableFiles = collectExportableFiles;
  PB.renderSingleMenu = renderSingleMenu;
  PB.computePackZipLabel = computePackZipLabel;
  PB.renderPackMenu = renderPackMenu;
  PB.renderLlmGenMenu = renderLlmGenMenu;
  PB.renderExportToolbar = renderExportToolbar;
  PB.stopLlmTimer = stopLlmTimer;
  PB.getAdvTask = getAdvTask;
  PB.hasAnyRunningAdvTask = hasAnyRunningAdvTask;
  PB.stopAdvTimer = stopAdvTimer;
  PB.bindCodeEvents = bindCodeEvents;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);
