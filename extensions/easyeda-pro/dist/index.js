// PinBridge-EDA · MIT · 经典脚本入口，仅按公开能力绑定当前宿主。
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

  function detectHostCapabilities(hostOverride) {
    if (hostOverride === undefined) hostOverride = read(globalThis, "eda");
    const hasHost = hostOverride !== null && ["object", "function"].includes(typeof hostOverride);
    return { hasHost };
  }

  // Some editor proxies throw even on property reads. Preserve each method's receiver.
  function read(object, key) {
    try { return object?.[key]; } catch { return undefined; }
  }

  function method(object, key) {
    const fn = read(object, key);
    if (typeof fn === "function") return (...args) => Reflect.apply(fn, object, args);
  }

  function field(object, ...keys) {
    for (const key of keys) {
      const value = read(object, key);
      if (typeof value === "string" && value.trim()) return value.trim();
    }
  }

  // EDMT_EditorDocumentType: previews and library documents are separate editors.
  function documentType(value) {
    if (typeof value !== "string" && typeof value !== "number") return undefined;
    const name = String(value).trim().toLowerCase();
    if (["1", "sch", "schematic", "schematic_page"].includes(name)) return "sch";
    if (["3", "pcb"].includes(name)) return "pcb";
    if (["-1", "home"].includes(name)) return "home";
    return value;
  }

  function confirmed(result) {
    return result === true || result === undefined || read(result, "ok") === true;
  }

  function createEasyEdaHostAdapter(host = globalThis.eda) {
    const adapter = {};
    const api = (controller, name) => method(read(host, controller), name);
    const toast = api("sys_Message", "showToastMessage") || api("sys_ToastMessage", "showMessage");
    if (toast) adapter.notify = (message, type = "info") => toast(message, type);
    const dialog = api("sys_Dialog", "showInformationMessage");
    if (dialog) adapter.showAbout = (metadata = EXTENSION_METADATA) => dialog(
      metadata.displayName + " v" + metadata.version + " · " + metadata.license + "\n" +
      metadata.description + "\n仅连接本机回环地址。工具 0 报错 ≠ 可直接打样通电，" +
      "打样与通电前请核对原厂数据手册并运行原生 ERC/DRC。", "关于 PinBridge-EDA", "知道了");
    const panel = api("sys_IFrame", "openIFrame");
    if (panel) adapter.openPanel = () => panel("/iframe/index.html", 920, 680,
      "pinbridge-eda-panel", { title: "PinBridge-EDA 硬件验收与返工单" });

    const project = api("dmt_Project", "getCurrentProjectInfo");
    const document = api("dmt_SelectControl", "getCurrentDocumentInfo");
    if (document) adapter.getCurrentDocumentType = async () => {
      const info = await document();
      return documentType(read(info, "documentType") ?? read(info, "type"));
    };
    if (project) {
      const path = info => field(info, "path", "projectPath", "filePath");
      adapter.getCurrentProjectPath = async () => path(await project());
      adapter.getProjectContext = async () => {
        const info = await project();
        let type;
        try { type = await adapter.getCurrentDocumentType?.(); } catch { /* project still usable */ }
        return { projectName: field(info, "name", "projectName", "friendlyName"),
          projectPath: path(info), documentType: type };
      };
    }

    const drc = Object.create(null);
    const selectors = Object.create(null);
    for (const kind of ["sch", "pcb"]) {
      const check = api(kind + "_Drc", "check");
      if (check) drc[kind] = check;
      const hostController = kind + "_SelectControl";
      const control = read(host, hostController);
      const cross = method(control, "doCrossProbeSelect");
      const select = method(control, "doSelectPrimitives");
      if (cross || select) selectors[kind] = { cross, select, hostController };
    }
    if (Object.keys(drc).length) {
      adapter.supportsDrc = kind => typeof drc[kind] === "function";
      adapter.runNativeDrc = kind => adapter.supportsDrc(kind) && drc[kind](true, true, true);
    }
    if (Object.keys(selectors).length) {
      adapter.highlightInHost = async ({ kind, components = [], pins = [], nets = [], primitiveIds }) => {
        const controller = selectors[kind];
        if (!controller || !validTargets([components, pins, nets, primitiveIds])) return false;
        const { cross, select, hostController } = controller;
        let result;
        if (cross && (components.length || pins.length || nets.length)) {
          if (!pins.every(pin => /^\S+_\S+$/.test(pin))) return false;
          result = await cross(components, pins, nets, true, true);
        } else if (select && primitiveIds?.length) {
          // The public primitive selector accepts IDs, never reference designators or nets.
          result = await select(primitiveIds);
        } else return false;
        return { ok: confirmed(result), hostController };
      };
    }
    return adapter;
  }

  function adapterFor(options) {
    if (options.hostAdapter !== undefined) return options.hostAdapter;
    if (options.host === null) return undefined;
    const host = options.host ?? (typeof eda !== "undefined" ? eda : read(globalThis, "eda"));
    if (host != null && detectHostCapabilities(host).hasHost) return createEasyEdaHostAdapter(host);
  }

  async function resolveKind(adapter, requested) {
    const getType = method(adapter, "getCurrentDocumentType");
    const getContext = method(adapter, "getProjectContext");
    let current;
    try {
      if (getType) current = documentType(await getType());
      else if (getContext) {
        const context = await getContext();
        current = documentType(read(context, "documentType") ?? read(context, "kind"));
      }
    } catch { return undefined; }
    const kind = requested ?? current;
    if ((getType || current != null) && current !== kind) return undefined;
    return kind === "sch" || kind === "pcb" ? kind : undefined;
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
    if (!method(adapterFor(context), "getCurrentProjectPath")) {
      return missingBinding(context, "请在本地工作台选择工程，或为菜单操作提供宿主适配器。", { capabilities });
    }
    return { ok: true, capabilities, workbenchUrl, metadata: EXTENSION_METADATA };
  }

  function createBridgeClient(options = {}) {
    const baseUrl = assertLoopbackUrl(options.baseUrl);
    const adapter = adapterFor(options);
    const fetchImpl = options.fetchImpl ?? method(adapter, "fetchImpl") ?? read(globalThis, "fetch");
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
      if (confirmed(result)) {
        return { ok: true, workbenchUrl: fallback.workbenchUrl };
      }
    } catch {
      return fallback;
    }
    return fallback;
  }

  async function openWorkbench(options) {
    const adapter = adapterFor(options);
    const openPanel = method(adapter, "openPanel");
    const openUrl = method(adapter, "openUrl");
    const step = "请在浏览器打开 " + assertLoopbackUrl(options.baseUrl) + "。";
    if (openPanel) {
      const workbenchUrl = assertLoopbackUrl(options.baseUrl);
      const result = await perform(openPanel, options,
        guidance(workbenchUrl, "PANEL_OPEN_FAILED", "宿主未能打开内置面板。", step));
      return result.ok ? { ...result, mode: "iframe_panel" } : result;
    }
    if (!openUrl) return missingBinding(options, step);
    const client = createBridgeClient(options);
    const status = await client.status();
    if (!status.ok) return status;
    return perform(openUrl, client.baseUrl,
      guidance(client.baseUrl, "OPEN_FAILED", "宿主未能打开本地工作台。", step));
  }

  async function withProject(options, action) {
    const adapter = adapterFor(options);
    const client = createBridgeClient({ ...options, hostAdapter: adapter });
    const step = "请选择「打开本地工作台」填写路径，或传入 projectPath。";
    let projectPath = options.projectPath;
    if (projectPath == null) {
      const getPath = method(adapter, "getCurrentProjectPath");
      if (!getPath) return missingBinding(options, step);
      try {
        projectPath = await getPath();
      } catch {
        return guidance(client.baseUrl, "PROJECT_READ_FAILED", "无法从宿主读取工程路径。", step);
      }
    }
    if (typeof projectPath !== "string" || !projectPath.trim()) {
      return guidance(client.baseUrl, "PROJECT_PATH_REQUIRED", "缺少当前工程路径。", step);
    }
    return action(client, projectPath, adapter);
  }

  async function inspect(options) {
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

  async function copy(options) {
    const result = await inspect(options);
    if (!result.ok) return result;
    const markdown = result.repair_brief?.prompt_markdown;
    const url = result.workbenchUrl;
    if (typeof markdown !== "string" || !markdown.trim()) {
      return guidance(url, "BRIEF_MISSING", "体检结果中没有可复制的返工单。", "请在工作台重新体检。");
    }
    const adapter = adapterFor(options);
    const clipboard = options.clipboard;
    const write = typeof clipboard === "function" ? clipboard :
      method(clipboard, "writeText") || method(adapter, "writeClipboard") ||
      method(read(read(globalThis, "navigator"), "clipboard"), "writeText");
    const step = "请在内置面板手动复制脱敏返工单。";
    if (!write) {
      return guidance(url, "CLIPBOARD_UNAVAILABLE", "未配置剪贴板。", step, { markdown });
    }
    return perform(write, markdown,
      guidance(url, "CLIPBOARD_FAILED", "剪贴板写入失败。", step, { markdown }));
  }

  function validTargets(values) {
    const targets = values.filter(value => value != null);
    return targets.every(list => Array.isArray(list) && list.every(s => typeof s === "string" && s.trim()))
      && targets.some(list => list.length);
  }

  async function highlightTargets(options) {
    return withProject(options, async (client, projectPath, adapter) => {
      const { pins, nets, sessionId, primitiveIds } = options;
      let { components } = options;
      const step = "请在工作台选择冲突器件，确认工程、图页及位号或图元 ID 后重试。";
      const conflicts = method(adapter, "getConflictComponents");
      if (components == null && !pins && !nets && conflicts) {
        try {
          components = await conflicts(projectPath);
        } catch {
          return guidance(client.baseUrl, "TARGET_READ_FAILED", "无法获取冲突器件。", step);
        }
      }
      if (!validTargets([components, pins, nets])) {
        return guidance(client.baseUrl, "TARGETS_REQUIRED", "缺少有效的高亮目标。", step);
      }
      const result = await client.highlight({ projectPath, components, pins, nets, sessionId });
      const highlight = method(adapter, "highlightInHost");
      if (result.ok || !highlight) return result;
      const kind = await resolveKind(adapter, options.kind);
      if (!kind) return guidance(client.baseUrl, "DOCUMENT_TYPE_MISMATCH", "无法确认当前高亮图页。", step);
      try {
        const selected = await highlight({ kind, components, pins, nets, primitiveIds });
        // Only the built-in adapter can attest that a void controller actually ran.
        if (selected !== undefined && confirmed(selected)) {
          return { ok: true, mode: "host_select", hostController: field(selected, "hostController")
            || kind + "_SelectControl", workbenchUrl: client.baseUrl };
        }
      } catch { /* report both failures below */ }
      return guidance(client.baseUrl, "HOST_SELECT_FAILED", "工作台和当前画布均未确认高亮。", step,
        { workbenchCode: result.code });
    });
  }

  async function notify(adapter, message, type) {
    const send = method(adapter, "notify");
    if (!send) return false;
    try { return confirmed(await send(message, type)); } catch { return false; }
  }

  async function checkDrc(options) {
    const workbenchUrl = assertLoopbackUrl(options.baseUrl);
    const adapter = adapterFor(options);
    const run = method(adapter, "runNativeDrc");
    const step = "请打开目标原理图或 PCB，在编辑器中手动运行原生 DRC 并核对结果。";
    if (!run) return missingBinding(options, step);
    const kind = await resolveKind(adapter, options.kind);
    if (!kind) return guidance(workbenchUrl, "DOCUMENT_TYPE_MISMATCH", "当前文档类型未知或与请求不匹配。", step);
    try {
      const supports = method(adapter, "supportsDrc");
      if (supports && !await supports(kind)) return missingBinding(options, step);
      const result = await run(kind);
      if ((result === true || (result && typeof result === "object")) &&
          read(result, "ok") !== false && read(result, "success") !== false &&
          !read(result, "error") && !read(result, "skipped") && !read(result, "degraded")) {
        const toast = await notify(adapter, "已调用原生 DRC，请查看编辑器检查结果。", "info");
        return { ok: true, kind, result, workbenchUrl, toast };
      }
    } catch { /* no confirmed DRC result */ }
    return guidance(workbenchUrl, "NATIVE_DRC_FAILED", "原生 DRC 未通过或未返回有效结果。", step);
  }

  async function about(options) {
    const showAbout = method(adapterFor(options), "showAbout");
    const step = "请查看返回的 metadata 和扩展说明。";
    const extra = { metadata: EXTENSION_METADATA };
    if (!showAbout) return missingBinding(options, step, extra);
    return perform(showAbout, EXTENSION_METADATA,
      guidance(assertLoopbackUrl(options.baseUrl), "ABOUT_FAILED", "宿主无法显示扩展信息。", step, extra));
  }

  // A menu invocation may have no caller to display a returned diagnostic.
  async function menuAction(options, run, successMessage) {
    const hostAdapter = adapterFor(options);
    const result = await run({ ...options, hostAdapter });
    if (!result.ok && result.code === "PROJECT_PATH_REQUIRED" && (run === inspect || run === copy) && method(hostAdapter, "openPanel")) {
      const opened = await openWorkbench({ ...options, hostAdapter });
      if (opened.ok && opened.mode === "iframe_panel") {
        result.panelOpened = true;
        result.messageZh = "宿主未提供本机路径，已打开内置面板。";
        result.nextSteps = ["请选择工程后体检或复制返工单。"];
      }
    }
    if (!result.ok) {
      await notify(hostAdapter, result.messageZh + result.nextSteps[0], "warn");
    } else if (successMessage) {
      await notify(hostAdapter, successMessage(result), "info");
    }
    return result;
  }

  function openLocalWorkbench(options = {}) {
    return menuAction(options, openWorkbench);
  }

  function inspectCurrentProject(options = {}) {
    return menuAction(options, inspect, ({ repair_brief: brief }) =>
      brief ? "体检完成 · P0 " + (brief.p0_count ?? "—") + " · P1 " + (brief.p1_count ?? "—")
        : "已收到工程分析，请在工作台查看详情。");
  }

  function copyRepairBrief(options = {}) {
    return menuAction(options, copy, () => "已复制脱敏返工单，请核对后分享。");
  }

  function highlightConflictComponents(options = {}) {
    return menuAction(options, highlightTargets, () => "高亮请求已确认，请核对画布。");
  }

  function runNativeDrcCheck(options = {}) {
    return menuAction(options, checkDrc);
  }

  function showAboutPinBridge(options = {}) {
    return menuAction(options, about);
  }

  return {
    activate, openLocalWorkbench, inspectCurrentProject, copyRepairBrief,
    highlightConflictComponents, runNativeDrcCheck, showAboutPinBridge,
    assertLoopbackUrl, detectHostCapabilities, createBridgeClient, createEasyEdaHostAdapter, EXTENSION_METADATA,
  };
})();

if (typeof module !== "undefined" && module.exports) module.exports = edaEsbuildExportName;
if (typeof globalThis !== "undefined") globalThis.edaEsbuildExportName = edaEsbuildExportName;
