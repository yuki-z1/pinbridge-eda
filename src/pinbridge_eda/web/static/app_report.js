(function (PB) {
  "use strict";

  var requestId = 0;

  function resetReportPanel() {
    requestId++;
    PB.$("btnExportHtmlReport").disabled = true;
    PB.$("convergenceSummary").textContent = "至少需要 2 次体检记录才能生成收敛轨迹";
    PB.$("convergenceSvgBox").textContent = "";
  }

  function refreshConvergence() {
    var path = PB.S.projectPath, id = ++requestId;
    if (!path || !PB.S.analyzeData) return;
    var summary = PB.$("convergenceSummary"), box = PB.$("convergenceSvgBox");
    PB.$("btnExportHtmlReport").disabled = PB.isIncompleteProject();
    return PB.Api.request("/api/convergence", "POST", { project_path: path }).then(function (result) {
      if (id !== requestId || path !== PB.S.projectPath) return;
      box.textContent = "";
      if (!result.available) {
        summary.textContent = result.message + "（已有 " + result.snapshot_count + " 次）";
        return;
      }
      var stats = result.summary;
      summary.textContent = "最近 " + result.snapshot_count + " 轮 · P0 " + stats.initial_p0 + " → " +
        stats.final_p0 + " · P1 " + stats.initial_p1 + " → " + stats.final_p1 +
        " · 新增 " + stats.total_introduced + " 项 · 已解决 " + stats.total_resolved + " 项。静态检查不代表通电放行。";
      if ((result.transitions || []).some(function (step) { return step.has_functional_regression; })) {
        summary.textContent += " 检测到功能变化，请核对器件和网络连接（不计入 P0/P1）。";
      }
      // Only the server-rendered chart, with escaped labels, is inserted here.
      box.innerHTML = result.svg;
    }).catch(function (error) {
      if (id !== requestId) return;
      box.textContent = "";
      summary.textContent = "轨迹读取失败，" + error.message;
    });
  }

  async function downloadHtmlReport() {
    var button = PB.$("btnExportHtmlReport"), seq = PB.S.loadSeq;
    button.disabled = true;
    try {
      var response = await fetch("/api/export-html-report", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_path: PB.S.projectPath, mcu_designator: PB.S.mcuOverride || null })
      });
      if (!response.ok) throw new Error((await response.json()).error || "报告生成失败");
      var match = /filename="([\w.-]+\.html)"/.exec(response.headers.get("Content-Disposition") || "");
      var blob = await response.blob();
      if (seq === PB.S.loadSeq) PB.downloadBlob(match ? match[1] : "project_signoff_report.html", blob);
    } catch (error) {
      if (seq === PB.S.loadSeq) PB.toast(error.message, "warn");
    } finally {
      if (seq === PB.S.loadSeq) button.disabled = false;
    }
  }

  function bindReportEvents() {
    PB.$("btnRefreshConvergence").addEventListener("click", refreshConvergence);
    PB.$("btnExportHtmlReport").addEventListener("click", downloadHtmlReport);
  }

  PB.resetReportPanel = resetReportPanel;
  PB.refreshConvergence = refreshConvergence;
  PB.bindReportEvents = bindReportEvents;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);
