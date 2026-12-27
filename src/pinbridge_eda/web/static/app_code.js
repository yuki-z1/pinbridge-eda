(function (PB) {
  "use strict";
  var $ = PB.$, esc = PB.esc, S = PB.S;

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
    return !!(S.checkDone && !S.running && !S.projectLoading && S.projectPath && S.analyzeData && S.generateData && !PB.isIncompleteProject());
  }

  function llmBlockReasonText() {
    if (S.running || S.projectLoading) return "正在执行一键体检，完成后可用";
    if (PB.isIncompleteProject()) return "当前工程缺少原理图文件，无法调用模型生成";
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
    return !!(S.llmGenerateData && PB.hasLlmResultForFile(fileId) && modeMap[fileId] === "llm");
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
    if (PB.isFileInLlmMode(targetFile)) {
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
    PB.stopLlmTimer();
    S.llmRunning = false;
    Object.keys(S.advTasks || {}).forEach(function (k) {
      if (k.indexOf(projPrefix) !== 0) return;
      var tk = S.advTasks[k];
      if (tk && tk.abortCtrl) {
        try { tk.abortCtrl.abort(); } catch (e) {}
      }
      delete S.advTasks[k];
    });
    if (!PB.hasAnyRunningAdvTask()) PB.stopAdvTimer();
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
      model: PB.getBundleModelName(genRes) || fallbackModel || "模型生成",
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
    if (PB.isFileInLlmMode(targetFile)) {
      return PB.getBundleModelName(S.llmGenerateData, targetFile) || "模型生成";
    }
    return "本机提取";
  }

  function renderCodePage() {
    var fileChanged = S.renderedFile !== S.file;
    S.renderedFile = S.file;
    if (fileChanged) { $("codeBox").scrollTop = 0; var codeCard = $("codeBox").closest(".code-card"); if (codeCard) codeCard.scrollTop = 0; }
    PB.renderCompilerHint();
    PB.renderExportToolbar();
    var halSel = $("halTargetSel");
    var halBadge = S.halSwitching ? '<span class="src-badge local">切换 HAL 中…</span>' : "";
    if (halSel && halSel.value !== (S.halTarget || "generic")) {
      halSel.value = S.halTarget || "generic";
    }
    var coreHtml = PB.getActiveCoreFiles().map(function (f) {
      var isHal = HAL_FILES.some(function (hf) { return hf.id === f.id; });
      var hasModelVer = !isHal && PB.hasLlmResultForFile(f.id);
      var inLlm = !isHal && PB.isFileInLlmMode(f.id);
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
          var key = PB.advCacheKey(a.featureId);
          var tk = PB.getAdvTask(key);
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
    var checkReady = PB.isCheckReadyForLlm();

    var advCancelBtn = $("btnAdvCancel");

    if (advItem) {
      $("advBanner").classList.remove("hidden");
      if (llmDisclaimer) llmDisclaimer.classList.add("hidden");
      if (toggleViewBtn) toggleViewBtn.classList.add("hidden");
      $("traceSeg").classList.add("hidden");
      $("traceView").classList.add("hidden");

      var curReqKey = PB.advCacheKey(advItem.featureId);
      var curTask = PB.getAdvTask(curReqKey);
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
      advBtn.title = checkReady ? ("独立调用当前模型生成「" + advItem.title + "」（支持多任务并行）") : PB.llmBlockReasonText();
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

    var fileHasLlm = PB.hasLlmResultForFile(S.file);
    var showingLlm = PB.isFileInLlmMode(S.file);
    if (toggleViewBtn) {
      toggleViewBtn.classList.toggle("hidden", !fileHasLlm);
      toggleViewBtn.classList.toggle("view-switch-active", showingLlm);
      toggleViewBtn.textContent = showingLlm ? "切回本机数据" : "查看模型结果";
    }
    if (llmDisclaimer) {
      llmDisclaimer.classList.toggle("hidden", !showingLlm);
    }

    var cur = PB.getActiveCoreFiles().find(function (f) { return f.id === S.file; }) || FILES[0];
    var gen = getActiveCodeBundle(S.file);
    var curBadge = showingLlm
      ? ('<span class="src-badge llm">模型生成 · ' + esc(PB.getBundleModelName(gen, S.file) || "LLM") + "</span>")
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

  PB.HAL_FILES = HAL_FILES;
  PB.getActiveCoreFiles = getActiveCoreFiles;
  PB.LLM_CORE_TARGETS = LLM_CORE_TARGETS;
  PB.isCheckReadyForLlm = isCheckReadyForLlm;
  PB.llmBlockReasonText = llmBlockReasonText;
  PB.hasLlmResultForFile = hasLlmResultForFile;
  PB.isFileInLlmMode = isFileInLlmMode;
  PB.getSelectedLlmTargets = getSelectedLlmTargets;
  PB.ADV_FEATURES = ADV_FEATURES;
  PB.advCacheKey = advCacheKey;
  PB.renderCompilerHint = renderCompilerHint;
  PB.getBoardSlugName = getBoardSlugName;
  PB.invalidateLlmArtifacts = invalidateLlmArtifacts;
  PB.mergeLlmGenerateResult = mergeLlmGenerateResult;
  PB.getBundleModelName = getBundleModelName;
  PB.shortModelLabel = shortModelLabel;
  PB.getActiveViewLabel = getActiveViewLabel;
  PB.renderCodePage = renderCodePage;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);
