(function (PB) {
  "use strict";

  let revision = 0, baseline = null, prompts = [], busy = false, dirty = false;
  const el = name => PB.$("gate" + name);
  const show = (name, text = "") => { el(name).textContent = text; };
  const json = value => JSON.stringify(value, null, 2);
  const item = (parent, tag, text) => {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.appendChild(node);
    return node;
  };
  const badge = (parent, text, state) => {
    const node = item(parent, "span", text);
    node.className = "gate-badge";
    node.dataset.state = state;
  };

  function gateChecks(parent, states, options) {
    for (const state of options || [...new Set(Object.values(states))]) {
      const names = Object.keys(states).filter(k => states[k] === state);
      badge(parent, state + " · " + names.length, state);
      if (names.length) item(parent, "div", names.join(" · "));
    }
  }

  function gateList(parent, title, lines) {
    const block = item(parent, "details", "");
    item(block, "summary", title + " · " + lines.length);
    if (lines.length) item(block, "pre", lines.join("\n"));
  }

  function gateRequirements(req, evaluation) {
    baseline = req;
    dirty = false;
    show("Manual");
    show("Baseline", req ? json(req) : "尚未生成");
    show("Evaluation", evaluation ? evaluation.summary_zh : "请先生成需求草案，再逐项确认。");
    for (const key of ["Save", "Reset", "UseSaved"]) el(key).disabled = !req;
    if (!req) el("UseSaved").checked = false;
    if (!evaluation) return;
    for (const row of req.manual_verify_items) {
      const label = item(el("Manual"), "label", "");
      const box = item(label, "input", "");
      box.type = "checkbox";
      box.checked = row.status === "verified";
      box.onchange = () => {
        row.status = box.checked ? "verified" : "pending";
        dirty = true;
        show("Baseline", json(req));
        show("Message", "勾选尚未保存，下方统计与门禁仍使用已存清单。");
      };
      label.append(" " + (row.stage === "hardware_bench" ? "实物" : "人工") + " · " + row.description);
    }
    const groups = {regressed:"退化", pending_manual:"待人工", pending_hardware:"待实物", verified:"已验"};
    for (const [key, title] of Object.entries(groups)) {
      gateList(el("Evaluation"), title, evaluation[key].map(r =>
        [r.id, r.code, r.message || r.description].filter(Boolean).join(" · ")));
    }
    if (evaluation.impact_summary != null) {
      const imp = evaluation.impact_summary;
      const text = imp.has_impact
        ? "影响分析（" + (imp.affected_designators || []).length + " 个受影响位号）：" + (imp.lines_zh || []).join("；")
        : "影响分析：无退化变更（器件参数、供电轨与接口保持一致）";
      const note = item(el("Evaluation"), "p", text);
      note.className = imp.has_impact ? "gate-impact has-impact" : "gate-impact";
    }
  }

  function resetGatePage() {
    ++revision;
    busy = dirty = false;
    baseline = null;
    prompts = [];
    el("Panel").disabled = true;
    for (const key of ["Checks","Coverage","Decision","Manual","Evaluation","Baseline","Evidence","Prompt","Message"]) show(key);
    for (const key of ["Native","File","Report"]) el(key).value = "";
    el("UseSaved").checked = false;
    show("Project", "请选择完整工程");
  }

  async function gateRequest(route, body, render) {
    if (busy || !PB.S.projectPath) return;
    const id = ++revision;
    busy = el("Panel").disabled = true;
    show("Message", "正在核对…");
    try {
      const data = await PB.Api.request("/api/gate/" + route, "POST", {
        project_path: PB.S.projectPath,
        ...(route === "verify-evidence" ? {} : {mcu_designator: PB.S.mcuOverride || null}),
        ...body
      });
      if (id !== revision) return;
      show("Message", "");
      render(data);
    } catch (error) {
      if (id === revision) show("Message", error.message);
    } finally {
      if (id === revision) busy = el("Panel").disabled = false;
    }
  }

  function gatePrompt() {
    show("Prompt", prompts[el("Template").selectedIndex] || "");
  }

  function refreshGatePage() {
    if (PB.S.page !== "gate" || !PB.S.analyzeData || busy) return;
    show("Decision");
    show("Evidence");
    show("Checks");
    show("Coverage");
    return gateRequest("overview", {}, data => {
      show("Project", data.project_name + " · SHA-256 " + data.project_fingerprint.project_digest.slice(0, 12));
      gateChecks(el("Checks"), data.check_statuses, data.status_options);
      const c = data.parse_coverage;
      show("Coverage", c ? "核心图元记录 " + (c.parsed_records - c.ignored_metadata_count - c.unhandled_record_count)
        + " · 已知忽略的非电气元数据 " + c.ignored_metadata_count + "\n未知记录 " + c.unhandled_record_count
        + " · 跳过行 " + c.warning_skipped_lines + " · 未识别内嵌文档 " + c.unrecognized_embedded_docs
        + " " + c.unhandled_record_types.join("、") : "解析覆盖率未知");
      if (!dirty) gateRequirements(data.saved_requirements, data.requirements_eval);
      else show("Message", "保留了未保存的勾选，请保存后重新核对。");
      prompts = data.prompt_templates;
      gatePrompt();
    });
  }

  function bindGateEvents() {
    for (const action of ["Init","Save","Reset"]) {
      el(action).onclick = () => {
        if (action !== "Save" && baseline && !window.confirm("此操作将替换或清除当前工程的已存清单，继续吗？")) return;
        gateRequest("requirements", {action: action.toLowerCase(), requirements: action === "Save" ? baseline : null}, data => {
          gateRequirements(data.requirements, data.evaluation);
          show("Decision");
          show("Message", data.saved ? "清单已保存并重新核对。" : "清单已重置。");
        });
      };
    }
    el("Run").onclick = () => {
      show("Decision");
      gateRequest("run-stage", {stage: el("Stage").value, use_saved_requirements: el("UseSaved").checked,
        native_report_json: el("Native").value.trim() || null}, data => {
        const box = el("Decision");
        badge(box, data.stage + " · " + data.decision, data.decision === "READY_FOR_NEXT_STAGE" ? "PASS" : "FAIL");
        item(box, "p", "有效 P0 " + data.effective_p0_count + " · 待确认 P1 " + data.effective_p1_count
          + "\n" + data.decision_reasons.join("\n"));
        gateChecks(box, data.check_statuses);
        if (data.pending_actions.length) gateList(box, "待办", data.pending_actions);
        if (data.requirements_check) item(box, "p", data.requirements_check.summary_zh);
      });
    };
    el("Report").oninput = () => show("Evidence");
    el("File").onchange = async () => {
      const file = el("File").files[0], seq = PB.S.loadSeq;
      show("Evidence");
      el("Report").value = "";
      if (!file) return;
      if (file.size > 2097152) return show("Evidence", "报告超过 2 MB");
      try {
        const text = await file.text();
        if (seq === PB.S.loadSeq && file === el("File").files[0]) el("Report").value = text;
      } catch {
        if (seq === PB.S.loadSeq) show("Evidence", "无法读取文件");
      }
    };
    el("Verify").onclick = () => {
      show("Evidence");
      gateRequest("verify-evidence", {report_json: el("Report").value}, data => {
        const box = el("Evidence");
        badge(box, data.status, data.ok ? "PASS" : "FAIL");
        item(box, "p", data.message_zh + "\n旧指纹：" + (data.expected_digest || "缺失") + "\n新指纹：" + data.actual_digest);
        for (const [key, name] of [["changed_files","修改"],["added_files","新增"],["removed_files","删除"]]) {
          gateList(box, name, data[key]);
        }
      });
    };
    el("Template").onchange = gatePrompt;
    el("Copy").onclick = () => PB.copyText(el("Prompt").textContent, "接入提示词已复制");
  }

  PB.resetGatePage = resetGatePage;
  PB.refreshGatePage = refreshGatePage;
  PB.bindGateEvents = bindGateEvents;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);
