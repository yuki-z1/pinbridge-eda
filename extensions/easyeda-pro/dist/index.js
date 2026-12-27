// PinBridge-EDA · MIT · 经典脚本入口，宿主绑定仅由调用方显式注入。
var edaEsbuildExportName = (function () {
  "use strict";

  const DEFAULT_URL = "http://127.0.0.1:8765";
  const EXTENSION_METADATA = Object.freeze({
    name: "pinbridge-eda-bridge",
    displayName: "PinBridge-EDA 嵌入式硬件验收与代码桥接",
    version: "0.2.1",
    publisher: "yuki-z1",
    license: "MIT",
    description: "个人开源参赛作品，非嘉立创 / EasyEDA 官方出品",
  });

  // 只接受字面回环源。避免 URL 解析器将整数、八进制或缩写地址规范化为回环。
  function assertLoopbackUrl(raw = DEFAULT_URL) {
    const match = typeof raw === "string" &&
      /^http:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?\/?$/i.exec(raw);
    const port = match && Number(match[2] || 80);
    if (!match || port < 1 || port > 65535) {
      throw new Error("仅允许 http://127.0.0.1、http://localhost 或 http://[::1] 回环地址及有效端口。");
    }
    return "http://" + match[1].toLowerCase() + (port === 80 ? "" : ":" + port);
  }

  function detectHostCapabilities(hostOverride = globalThis.eda) {
    // 12/28 适配点。存在宿主对象不代表已授权或已绑定任何方法。
    const hasHost = hostOverride !== null && ["object", "function"].includes(typeof hostOverride);
    return { hasHost };
  }

  function guidance(workbenchUrl, code, messageZh, step, extra = {}) {
    return { ok: false, degraded: true, code, messageZh, nextSteps: [step], workbenchUrl, ...extra };
  }

  function missingBinding(options, step, extra) {
    const url = assertLoopbackUrl(options.baseUrl);
    const { hasHost } = detectHostCapabilities(options.host);
    return hasHost || options.hostAdapter
      ? guidance(url, "ADAPTER_REQUIRED", "当前操作缺少已核实的宿主绑定。", step, extra)
      : guidance(url, "HOST_UNAVAILABLE", "未检测到编辑器宿主。", step, extra);
  }

  function activate(context = {}) {
    const capabilities = detectHostCapabilities(context.host);
    const workbenchUrl = assertLoopbackUrl(context.baseUrl);
    if (typeof context.hostAdapter?.getCurrentProjectPath !== "function") {
      return missingBinding(context, "请在本地工作台选择工程，或为菜单操作提供宿主适配器。", { capabilities });
    }
    return { ok: true, capabilities, workbenchUrl, metadata: EXTENSION_METADATA };
  }

  function createBridgeClient(options = {}) {
    const baseUrl = assertLoopbackUrl(options.baseUrl);
    const adapter = options.hostAdapter;
    const fetchImpl = options.fetchImpl ?? adapter?.fetchImpl?.bind(adapter) ?? globalThis.fetch;
    const retry = "请启动本地 PinBridge-EDA 工作台，确认地址、端口和外部交互权限后重试。";

    async function request(path, payload) {
      if (typeof fetchImpl !== "function") {
        return guidance(baseUrl, "FETCH_UNAVAILABLE", "当前环境没有可用的回环请求能力。", retry);
      }
      const init = {
        method: payload ? "POST" : "GET",
        headers: { Accept: "application/json" },
        redirect: "error",
        credentials: "omit",
      };
      if (payload) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(payload);
      }
      let response;
      try {
        response = await fetchImpl(baseUrl + path, init);
      } catch {
        return guidance(baseUrl, "WORKBENCH_UNAVAILABLE", "无法连接本地工作台。", retry);
      }
      if (!response?.ok || response.redirected) {
        return guidance(baseUrl, "HTTP_ERROR", "工作台请求失败或发生重定向。",
          "请检查工作台状态和工程路径后重试。", { httpStatus: response?.status });
      }
      let data;
      try {
        data = await response.json();
      } catch {
        return guidance(baseUrl, "INVALID_RESPONSE", "工作台未返回有效 JSON。", retry);
      }
      if (data?.ok !== true || data.offline || data.skipped || data.degraded || data.service_ready === false) {
        return guidance(baseUrl, "WORKBENCH_REJECTED", "工作台未确认操作成功。",
          path === "/api/highlight" ? "请确认在编辑器中已打开目标工程及图页，并核对高亮目标。" : retry);
      }
      return data;
    }

    return {
      baseUrl,
      status: () => request("/api/status"),
      analyze: (projectPath) => request("/api/analyze", { project_path: projectPath, live: false }),
      highlight: (targets) => request("/api/highlight", {
        project_path: targets.projectPath, components: targets.components,
        pins: targets.pins, nets: targets.nets, session_id: targets.sessionId,
      }),
    };
  }

  // 宿主写操作可返回 void（如 Clipboard.writeText），显式失败或拒绝均须降级。
  async function perform(write, value, fallback) {
    try {
      const result = await write(value);
      if (result === undefined || result === true || result?.ok === true) {
        return { ok: true, workbenchUrl: fallback.workbenchUrl };
      }
    } catch {
      return fallback;
    }
    return fallback;
  }

  async function openLocalWorkbench(options = {}) {
    const adapter = options.hostAdapter;
    const step = "请手动打开返回的 workbenchUrl，可在「代码与报告」页生成草稿。";
    if (typeof adapter?.openUrl !== "function") return missingBinding(options, step);
    const client = createBridgeClient(options);
    const status = await client.status();
    if (!status.ok) return status;
    return perform(adapter.openUrl.bind(adapter), client.baseUrl,
      guidance(client.baseUrl, "OPEN_FAILED", "宿主未能打开本地工作台。", step));
  }

  async function withProject(options, action) {
    const client = createBridgeClient(options);
    const step = "请在工作台选择工程，或传入 projectPath。";
    let projectPath = options.projectPath;
    if (projectPath == null) {
      const adapter = options.hostAdapter;
      if (typeof adapter?.getCurrentProjectPath !== "function") return missingBinding(options, step);
      try {
        projectPath = await adapter.getCurrentProjectPath();
      } catch {
        return guidance(client.baseUrl, "PROJECT_READ_FAILED", "无法从宿主读取工程路径。", step);
      }
    }
    if (typeof projectPath !== "string" || !projectPath.trim()) {
      return guidance(client.baseUrl, "PROJECT_PATH_REQUIRED", "缺少当前工程路径。", step);
    }
    return action(client, projectPath);
  }

  async function inspectCurrentProject(options = {}) {
    return withProject(options, async (client, path) => {
      const data = await client.analyze(path);
      if (!data.ok) return data;
      if (!data.analysis && !data.repair_brief) {
        return guidance(client.baseUrl, "ANALYSIS_MISSING", "工作台未返回体检结果。",
          "请在工作台核对工程内容与版本。");
      }
      return { ok: true, workbenchUrl: client.baseUrl, analysis: data.analysis, repair_brief: data.repair_brief };
    });
  }

  async function copyRepairBrief(options = {}) {
    const result = await inspectCurrentProject(options);
    if (!result.ok) return result;
    const markdown = result.repair_brief?.prompt_markdown;
    const url = result.workbenchUrl;
    if (typeof markdown !== "string" || !markdown.trim()) {
      return guidance(url, "BRIEF_MISSING", "体检结果中没有可复制的返工单。", "请在工作台重新体检。");
    }
    const adapter = options.hostAdapter;
    const clipboard = options.clipboard;
    const write = typeof clipboard === "function" ? clipboard :
      typeof clipboard?.writeText === "function" ? clipboard.writeText.bind(clipboard) :
      typeof adapter?.writeClipboard === "function" ? adapter.writeClipboard.bind(adapter) : null;
    const step = "请手动复制返回的 markdown，仅分享脱敏返工单。";
    if (!write) {
      return guidance(url, "CLIPBOARD_UNAVAILABLE", "未配置剪贴板。", step, { markdown });
    }
    return perform(write, markdown,
      guidance(url, "CLIPBOARD_FAILED", "剪贴板写入失败。", step, { markdown }));
  }

  async function highlightConflictComponents(options = {}) {
    return withProject(options, async (client, projectPath) => {
      const { pins, nets, sessionId } = options;
      let { components } = options;
      const step = "请在体检结果中选择冲突器件，确认目标工程后重试。";
      if (components == null && !pins && !nets && typeof options.hostAdapter?.getConflictComponents === "function") {
        try {
          components = await options.hostAdapter.getConflictComponents(projectPath);
        } catch {
          return guidance(client.baseUrl, "TARGET_READ_FAILED", "无法获取冲突器件。", step);
        }
      }
      const targets = [components, pins, nets].filter(value => value != null);
      if (!targets.some(value => value.length) ||
          !targets.every(list => Array.isArray(list) && list.every(s => typeof s === "string" && s.trim()))) {
        return guidance(client.baseUrl, "TARGETS_REQUIRED", "缺少有效的高亮目标。", step);
      }
      return client.highlight({ projectPath, components, pins, nets, sessionId });
    });
  }

  async function showAboutPinBridge(options = {}) {
    const adapter = options.hostAdapter;
    const step = "请查看返回的 metadata 和扩展说明。";
    const extra = { metadata: EXTENSION_METADATA };
    if (typeof adapter?.showAbout !== "function") return missingBinding(options, step, extra);
    return perform(adapter.showAbout.bind(adapter), EXTENSION_METADATA,
      guidance(assertLoopbackUrl(options.baseUrl), "ABOUT_FAILED", "宿主无法显示扩展信息。", step, extra));
  }

  return {
    activate, openLocalWorkbench, inspectCurrentProject, copyRepairBrief,
    highlightConflictComponents, showAboutPinBridge,
    assertLoopbackUrl, detectHostCapabilities, createBridgeClient, EXTENSION_METADATA,
  };
})();

if (typeof module !== "undefined" && module.exports) module.exports = edaEsbuildExportName;
if (typeof globalThis !== "undefined") globalThis.edaEsbuildExportName = edaEsbuildExportName;
