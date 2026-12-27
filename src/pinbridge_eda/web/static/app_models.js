(function (PB) {
  "use strict";
  var $ = PB.$, esc = PB.esc, S = PB.S, Api = PB.Api;

  /* =========================================================
   * 10. 页面渲染：5. 模型设置（真实配置 + 订阅密钥错配拦截）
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
    PB.renderPcbLayoutPanel();
    if (S.page === "layout") PB.renderLayoutPage();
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
          PB.toast("已切换为官方订阅专属端点，不会误走按量付费");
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

  function bindModelEvents() {
    // 模型设置
    $("cfgList").addEventListener("change", function (e) {
      var pick = e.target.closest("[data-model-pick]");
      if (!pick) return;
      var id = pick.getAttribute("data-model-pick");
      var chosenModel = pick.value;
      Api.mutateModels({ action: "set_active", id: id, model: chosenModel }).then(function (st) {
        PB.applyModels(st); PB.renderModelsPage(); PB.renderTop(); PB.renderCodePage();
        PB.toast("已切换当前生效模型为 " + chosenModel);
      }).catch(function (err) {
        PB.toast(err.message || "切换模型失败", "bad");
      });
    });
    $("cfgList").addEventListener("click", function (e) {
      var ts = e.target.closest("[data-test]");
      if (ts) {
        var tid = ts.getAttribute("data-test");
        ts.disabled = true;
        ts.textContent = "测试中…";
        Api.mutateModels({ action: "test", id: tid }).then(function (res) {
          PB.toast(res.message || (res.ok ? "连接成功" : "连接测试失败"), res.ok ? undefined : "bad");
        }).catch(function (err) {
          PB.toast(err.message || "连接测试失败", "bad");
        }).finally(function () {
          ts.disabled = false;
          ts.textContent = "测试连接";
        });
        return;
      }
      var us = e.target.closest("[data-use]");
      if (us) {
        Api.mutateModels({ action: "set_active", id: us.getAttribute("data-use") }).then(function (st) {
          PB.applyModels(st); PB.renderModelsPage(); PB.renderTop(); PB.renderCodePage();
          PB.toast("已切换当前生效模型");
        });
        return;
      }
      var dl = e.target.closest("[data-del]");
      if (dl) {
        Api.mutateModels({ action: "delete", id: dl.getAttribute("data-del") }).then(function (st) {
          PB.applyModels(st); PB.renderModelsPage(); PB.renderTop(); PB.renderCodePage();
          PB.toast("已从本机删除模型配置");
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
        PB.renderModelsPage();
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
          PB.applyModels(st); PB.renderModelsPage(); PB.renderTop(); PB.renderCodePage();
          PB.toast("已切换当前生效模型");
        }).catch(function (err) {
          PB.toast(err.message || "切换模型失败", "bad");
        });
      }
    });

    $("btnCopyAppDir").addEventListener("click", function () {
      var dirText = ($("appDirPath").textContent || "").trim();
      if (!dirText || dirText === "未获取到程序目录") {
        PB.toast("尚未获取到程序位置", "warn");
        return;
      }
      var btn = $("btnCopyAppDir");
      PB.copyText(dirText, "已复制程序所在位置", function () {
        btn.textContent = "✓ 已复制";
        setTimeout(function () { btn.textContent = "一键复制程序位置"; }, 1500);
      });
    });

    $("btnOpenAppDir").addEventListener("click", function () {
      var btn = $("btnOpenAppDir");
      if (btn.disabled) return;
      btn.disabled = true;
      Api.openAppDir().then(function (res) {
        PB.toast(res.message || "已打开程序文件夹");
      }).catch(function (err) {
        PB.toast(err.message || "打开程序文件夹失败", "bad");
      }).finally(function () {
        btn.disabled = false;
      });
    });

    $("cancelEdit").addEventListener("click", function () { PB.resetModelForm(); PB.renderModelsPage(); });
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
          PB.toast(S.discoverMessage, "bad");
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
          PB.toast("检测到 " + S.discoverModels.length + " 个可用模型");
        } else {
          S.discoverOpen = false;
          S.customModelOpen = true;
          PB.toast(S.discoverMessage || "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID", "warn");
        }
      }).catch(function (err) {
        S.discoverSource = "fallback";
        S.discoverMessage = err.message || "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。";
        S.discoverOpen = false;
        S.customModelOpen = true;
        PB.toast(S.discoverMessage, "warn");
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
        PB.toast("请先输入模型 ID", "warn");
        inp.focus();
        return;
      }
      var exists = S.formModels.indexOf(val) !== -1;
      S.formModels = dedupeModels(S.formModels.concat([val]));
      S.formSelectedModel = val;
      inp.value = "";
      renderModelPicker();
      PB.toast(exists ? ("模型 " + val + " 已在选用列表中，已设为当前使用模型") : ("已添加并选用 " + val));
    }
    $("btnAddCustomModel").addEventListener("click", addCustomModelFromInput);
    $("customModelInput").addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); addCustomModelFromInput(); }
    });

    $("btnCancel").addEventListener("click", function () { PB.resetModelForm(); PB.renderModelsPage(); });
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
          PB.toast(res.error || "订阅密钥与按量地址错配，已阻止保存", "bad");
          checkFormMismatch();
          return;
        }
        PB.applyModels(res);
        PB.resetModelForm();
        PB.renderModelsPage();
        PB.renderTop();
        PB.renderCodePage();
        PB.toast("已保存模型配置到本机");
      }).catch(function (err) {
        if (S.form === "custom") $("cIdErr").textContent = err.message;
        PB.toast(err.message || "保存失败", "bad");
      });
    });
  }

  PB.renderModelsPage = renderModelsPage;
  PB.resetModelForm = resetModelForm;
  PB.bindModelEvents = bindModelEvents;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);
