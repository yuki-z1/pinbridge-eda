"""嘉立创EDA专业版 CLI 会话桥接模块（lceda-pro session / invoke / 高亮与网表提取）。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from pinbridge_eda.cli_probe import find_lceda_cli, run_cli_command


class LcedaBridgeError(RuntimeError):
    """lceda-pro CLI 会话或脚本执行失败异常。"""


def _require_cli() -> Path:
    cli_path = find_lceda_cli()
    if cli_path is None:
        raise LcedaBridgeError("未找到 lceda-pro / easyeda-pro 可执行文件")
    return cli_path


def _unwrap_response(resp: dict[str, Any], action: str) -> Any:
    if not resp.get("ok"):
        err_json = resp.get("json")
        detail = err_json.get("error") if isinstance(err_json, dict) else resp.get("stderr") or resp.get("stdout_preview")
        raise LcedaBridgeError(f"{action} 失败: {detail}")
    payload = resp.get("json")
    return payload.get("value") if isinstance(payload, dict) else None


def list_sessions() -> list[dict[str, Any]]:
    """列出当前所有嘉立创EDA 编辑器会话。"""
    cli = _require_cli()
    resp = run_cli_command(cli, ["session", "list"], expect_json=True)
    value = _unwrap_response(resp, "session list")
    return value if isinstance(value, list) else []


def open_project(path: str | Path | None = None, headless: bool = False, timeout_sec: int = 60) -> dict[str, Any]:
    """打开工程或空白编辑器窗口并返回会话信息（含 sessionId）。"""
    cli = _require_cli()
    args = ["open"]
    if path is not None:
        args.extend(["--path", str(path).replace("\\", "/")])
    if headless:
        args.extend(["--headless", "true"])
    resp = run_cli_command(cli, args, expect_json=True, timeout_sec=timeout_sec)
    value = _unwrap_response(resp, "open")
    if not isinstance(value, dict) or "sessionId" not in value:
        raise LcedaBridgeError(f"open 未返回有效的 sessionId: {value}")
    return value


def close_session(session_id: str, destroy: bool = True) -> Any:
    """关闭指定 CLI 会话。"""
    cli = _require_cli()
    args = ["session", "close", "--session", str(session_id)]
    if destroy:
        args.append("--destroy")
    resp = run_cli_command(cli, args, expect_json=True)
    return _unwrap_response(resp, "session close")


def invoke(
    session_id: str,
    code: str,
    args: dict[str, Any] | list[Any] | None = None,
    timeout_ms: int = 60000,
) -> Any:
    """在指定会话中以内置扩展权限（--ext-uuid eda）执行异步 JS 代码片段。"""
    cli = _require_cli()
    cmd_args = [
        "invoke",
        "--session",
        str(session_id),
        "--ext-uuid",
        "eda",
        "--timeout",
        str(timeout_ms),
        "--code",
        code,
    ]
    if args is not None:
        cmd_args.extend(["--args", json.dumps(args, ensure_ascii=False)])

    resp = run_cli_command(
        cli,
        cmd_args,
        expect_json=True,
        timeout_sec=max(30, timeout_ms // 1000 + 15),
    )
    return _unwrap_response(resp, "invoke")


def ensure_schematic_open(session_id: str, wait_timeout_sec: float = 25.0) -> dict[str, Any]:
    """确保已激活至少一张原理图图页，以轻量 Python 轮询兼容 4.1.79+ 异步工程树建树窗口。"""
    probe_js = """
const out = { readyState: null, alreadyOpen: false, opened: false, docReady: null, pageUuid: null, pageName: null, pageCount: 0 };
try {
  if (eda.dmt_Project && typeof eda.dmt_Project.getReadyState === 'function') {
    out.readyState = await eda.dmt_Project.getReadyState();
  }
} catch (e) {}
try {
  const cur = await eda.dmt_Schematic.getCurrentSchematicPageInfo();
  if (cur && cur.uuid) {
    out.alreadyOpen = true;
    out.pageUuid = cur.uuid;
    out.pageName = cur.name || null;
  }
} catch (e) {}
let pages = [];
try {
  pages = (await eda.dmt_Schematic.getAllSchematicPagesInfo()) || [];
} catch (e) {}
out.pageCount = Array.isArray(pages) ? pages.length : 0;
if (!out.alreadyOpen && out.pageCount > 0 && pages[0] && pages[0].uuid) {
  const first = pages[0];
  const tabId = await eda.dmt_EditorControl.openDocument(first.uuid);
  if (tabId && eda.dmt_EditorControl && typeof eda.dmt_EditorControl.waitForDocumentReady === 'function') {
    try {
      out.docReady = Boolean(await eda.dmt_EditorControl.waitForDocumentReady(tabId, 15000));
    } catch (e) {}
  }
  out.opened = true;
  out.pageUuid = first.uuid;
  out.pageName = first.name || null;
}
return out;
""".strip()

    deadline = time.monotonic() + max(1.0, wait_timeout_sec)
    last_res: dict[str, Any] = {}
    while True:
        raw = invoke(session_id, probe_js, timeout_ms=30000)
        last_res = raw if isinstance(raw, dict) else {}
        if last_res.get("alreadyOpen") or last_res.get("opened"):
            return last_res
        if time.monotonic() >= deadline:
            return last_res
        time.sleep(0.8)


def get_editor_environment(session_id: str) -> dict[str, Any]:
    """只读查询编辑器环境与版本状态（不返回含本机用户名的绝对路径）。"""
    js_code = (
        "const paths = await eda.sys_FileSystem.getProjectsPaths();"
        "return {"
        "  isClient: eda.sys_Environment.isClient(),"
        "  isHalfOfflineMode: eda.sys_Environment.isHalfOfflineMode(),"
        "  version: eda.sys_Environment.getEditorCurrentVersion(),"
        "  projectDirsCount: Array.isArray(paths) ? paths.length : 0"
        "};"
    )
    result = invoke(session_id, js_code)
    return result if isinstance(result, dict) else {}


def fetch_netlist_and_drc(session_id: str) -> dict[str, Any]:
    """在已打开原理图的会话中提取官方网表、器件列表与严格 DRC 检查结果。"""
    js_code = """
const out = { netlist: null, components: [], drcViolations: [], errors: [] };
try {
  if (eda.sch_ManufactureData && typeof eda.sch_ManufactureData.getNetlistFile === 'function') {
    const f = await eda.sch_ManufactureData.getNetlistFile('PinBridge_NET', 'Protel2');
    if (f && typeof f.text === 'function') {
      out.netlist = await f.text();
    }
  }
} catch (e) {
  out.errors.push('getNetlistFile: ' + String(e));
}
if (!out.netlist) {
  try {
    out.netlist = await eda.sch_Netlist.getNetlist();
  } catch (e) {
    out.errors.push('getNetlist: ' + String(e));
  }
}
try {
  const comps = await eda.sch_PrimitiveComponent.getAll(undefined, true);
  out.components = (comps || []).map(c => ({
    primitiveId: c.getState_PrimitiveId ? c.getState_PrimitiveId() : undefined,
    designator: c.getState_Designator ? c.getState_Designator() : undefined,
    name: c.getState_Name ? c.getState_Name() : undefined,
  }));
} catch (e) {
  out.errors.push('getAll: ' + String(e));
}
try {
  out.drcViolations = await eda.sch_Drc.check(true, false, true);
} catch (e) {
  out.errors.push('drc: ' + String(e));
}
return out;
""".strip()
    result = invoke(session_id, js_code, timeout_ms=90000)
    return result if isinstance(result, dict) else {}


def highlight_targets(
    session_id: str,
    components: list[str] | None = None,
    pins: list[str] | None = None,
    nets: list[str] | None = None,
    primitive_ids: list[str] | None = None,
    zoom: bool = True,
) -> dict[str, Any]:
    """在原理图画布中按位号/引脚/网络进行交叉高亮，或按图元 ID 选中并可自动缩放定位。"""
    js_code = """
const a = __CLI__.args || {};
const res = { crossProbed: false, selected: false, selectedIds: [], selectedCount: 0, zoomed: false };
if ((a.components && a.components.length) || (a.pins && a.pins.length) || (a.nets && a.nets.length)) {
  res.crossProbed = Boolean(eda.sch_SelectControl.doCrossProbeSelect(a.components, a.pins, a.nets, true, true));
}
let targetIds = Array.isArray(a.primitiveIds) ? [...a.primitiveIds] : [];
if (targetIds.length === 0 && Array.isArray(a.components) && a.components.length > 0) {
  try {
    const want = new Set(a.components.map(x => String(x).trim()));
    const allComps = (await eda.sch_PrimitiveComponent.getAll(undefined, true)) || [];
    for (const c of allComps) {
      const des = c.getState_Designator ? String(c.getState_Designator() || '').trim() : '';
      const pid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : null;
      if (des && want.has(des) && pid) {
        targetIds.push(pid);
      }
    }
  } catch (e) {}
}
if (targetIds.length > 0) {
  res.selected = Boolean(await eda.sch_SelectControl.doSelectPrimitives(targetIds));
}
try {
  const ids = await eda.sch_SelectControl.getSelectedPrimitives_PrimitiveId();
  if (Array.isArray(ids)) {
    res.selectedIds = ids;
    res.selectedCount = ids.length;
  }
} catch (e) {}
if (a.zoom && res.selectedCount > 0) {
  try {
    res.zoomed = Boolean(await eda.dmt_EditorControl.zoomToSelectedPrimitives());
  } catch (e) {}
}
return res;
""".strip()
    result = invoke(
        session_id,
        js_code,
        args={
            "components": components,
            "pins": pins,
            "nets": nets,
            "primitiveIds": primitive_ids,
            "zoom": bool(zoom),
        },
    )
    return result if isinstance(result, dict) else {}
