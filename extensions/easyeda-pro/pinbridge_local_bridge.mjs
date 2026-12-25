/**
 * PinBridge-EDA 轻量本地桥接客户端（零第三方依赖 ES Module）。
 * 仅允许访问 127.0.0.1 / localhost 本地回环服务，不绑定任何未发布的官方扩展私有接口。
 */

const DEFAULT_BASE_URL = "http://127.0.0.1:8765";
const ALLOWED_LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);

function assertLoopbackUrl(rawUrl) {
  const parsed = new URL(rawUrl || DEFAULT_BASE_URL);
  if (parsed.protocol !== "http:") {
    throw new Error(`本地桥接仅支持 http:// 回环协议，当前为: ${parsed.protocol}`);
  }
  if (!ALLOWED_LOOPBACK_HOSTS.has(parsed.hostname)) {
    throw new Error(`安全拒绝：仅允许连接本地回环地址 (127.0.0.1 / localhost)，当前为: ${parsed.hostname}`);
  }
  return parsed.origin;
}

export class PinBridgeLocalClient {
  /**
   * @param {{ baseUrl?: string, fetchImpl?: typeof fetch }} [options]
   */
  constructor(options = {}) {
    this.baseUrl = assertLoopbackUrl(options.baseUrl || DEFAULT_BASE_URL);
    this.fetchImpl = options.fetchImpl || globalThis.fetch;
    if (typeof this.fetchImpl !== "function") {
      throw new Error("当前运行环境缺少 fetch 实现");
    }
  }

  async _get(path) {
    const resp = await this.fetchImpl(`${this.baseUrl}${path}`, {
      method: "GET",
      headers: { Accept: "application/json" },
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data?.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  async _post(path, payload) {
    const resp = await this.fetchImpl(`${this.baseUrl}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data?.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  status() {
    return this._get("/api/status");
  }

  analyze(projectPath, options = {}) {
    return this._post("/api/analyze", {
      project_path: projectPath,
      mcu_designator: options.mcuDesignator,
      live: Boolean(options.live),
      session_id: options.sessionId,
    });
  }

  generate(projectPath, options = {}) {
    return this._post("/api/generate", {
      project_path: projectPath,
      mcu_designator: options.mcuDesignator,
      allow_warnings: Boolean(options.allowWarnings),
      use_llm: Boolean(options.useLlm),
      hal_target: options.halTarget || "generic",
    });
  }

  diff(v1Path, v2Path, options = {}) {
    return this._post("/api/diff", {
      v1_path: v1Path,
      v2_path: v2Path,
      highlight: Boolean(options.highlight),
      session_id: options.sessionId,
    });
  }

  layoutCheck(projectPath, kind = "pcb") {
    return this._post("/api/layout-check", {
      project_path: projectPath,
      kind,
    });
  }

  highlight(targets = {}) {
    return this._post("/api/highlight", {
      components: targets.components,
      pins: targets.pins,
      nets: targets.nets,
      session_id: targets.sessionId,
      project_path: targets.projectPath,
    });
  }
}

export default PinBridgeLocalClient;
