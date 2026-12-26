"""嘉立创EDA专业版 CLI 会话桥接模块（lceda-pro session / invoke / 高亮与网表提取）。"""

from __future__ import annotations

import json
import os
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


def resolve_project_file(path: str | Path) -> Path:
    """将工程目录或工程索引文件路径解析为对应的 .eprj3/.eprj2/.eprj/.elib 索引文件。"""
    target = Path(path)
    if target.is_file():
        if target.suffix.lower() in {".eprj3", ".eprj2", ".eprj", ".elib"}:
            return target.resolve()
        raise LcedaBridgeError(f"不支持的工程索引文件类型: {target.name}")

    if target.is_dir():
        for ext in ("*.eprj3", "*.eprj2", "*.eprj"):
            matches = sorted(target.glob(ext), key=lambda p: p.name.lower())
            if matches:
                return matches[0].resolve()
        raise LcedaBridgeError(f"目录中未找到 .eprj3 / .eprj2 / .eprj 工程索引文件: {target}")

    raise LcedaBridgeError(f"工程路径不存在: {path}")


def has_client_project_profile(project_file: Path) -> bool:
    """检查 .eprj3 索引是否包含完整的客户端 profile.schematics/sheets 元数据（区分轻量离线样例）。"""
    if project_file.suffix.lower() != ".eprj3":
        return True
    try:
        data = json.loads(project_file.read_text(encoding="utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        return True
    if not isinstance(data, dict):
        return True
    profile = data.get("profile")
    if not isinstance(profile, dict):
        return False
    return bool(profile.get("schematics") or profile.get("sheets"))


def _norm_path_key(p: str | Path) -> str:
    """将路径规范化为大小写不敏感（Windows）的标准绝对路径对比键。"""
    raw = str(p or "").strip()
    if not raw:
        return ""
    try:
        resolved = str(Path(raw).resolve())
    except OSError:
        resolved = raw
    return os.path.normcase(os.path.normpath(resolved))


def find_matching_session(
    sessions: list[dict[str, Any]],
    project_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """从会话列表中匹配已打开具体工程的活跃会话（自动跳过 path 为空的开始主页面会话）。"""
    active_with_proj: list[dict[str, Any]] = []
    for sess in sessions or []:
        if not isinstance(sess, dict):
            continue
        if not sess.get("sessionId") or sess.get("status") == "closed":
            continue
        sess_path = str(sess.get("path") or "").strip()
        if not sess_path:
            continue
        active_with_proj.append(sess)

    if not active_with_proj:
        return None

    if project_path is None:
        return active_with_proj[0]

    target_keys: set[str] = set()
    try:
        proj_file = resolve_project_file(project_path)
        target_keys.add(_norm_path_key(proj_file))
        target_keys.add(_norm_path_key(proj_file.parent))
    except LcedaBridgeError:
        p_obj = Path(project_path)
        target_keys.add(_norm_path_key(p_obj))
        if p_obj.is_file():
            target_keys.add(_norm_path_key(p_obj.parent))

    target_keys.discard("")
    for sess in active_with_proj:
        s_raw = str(sess.get("path") or "").strip()
        s_key = _norm_path_key(s_raw)
        try:
            s_parent_key = _norm_path_key(Path(s_raw).parent)
        except OSError:
            s_parent_key = ""
        if s_key in target_keys or (s_parent_key and s_parent_key in target_keys):
            return sess
    return None


def bring_lceda_window_to_front(title_hint: str | None = None) -> bool:
    """在 Windows 下将匹配的嘉立创EDA/EasyEDA 主窗口还原并置于前台（失败安全返回 False）。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        matches: list[tuple[int, int]] = []
        hint = (title_hint or "").strip().lower()
        brand_tokens = ("嘉立创", "easyeda", "lceda")

        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _callback(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            low = title.lower()
            if not any(tok in low for tok in brand_tokens):
                return True
            score = 2 if (hint and hint in low) else 1
            matches.append((score, hwnd))
            return True

        user32.EnumWindows(enum_proc_type(_callback), 0)
        if not matches:
            return False

        matches.sort(key=lambda item: item[0], reverse=True)
        target_hwnd = matches[0][1]
        if user32.IsIconic(target_hwnd):
            user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(target_hwnd)
        return True
    except Exception:  # noqa: BLE001
        return False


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


def _validate_session_id(session_id: str) -> None:
    if (not isinstance(session_id, str) or not session_id.strip() or session_id.lstrip().startswith("-")
            or any(c in session_id for c in "\r\n\x00")):
        raise LcedaBridgeError("无效的 session_id：请提供非空且不以 - 开头的会话 ID")


def close_session(session_id: str, destroy: bool = True) -> Any:
    """关闭指定 CLI 会话。"""
    _validate_session_id(session_id)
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
    _validate_session_id(session_id)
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


def ensure_schematic_open(session_id: str, wait_timeout_sec: float = 50.0) -> dict[str, Any]:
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
        time.sleep(1.0)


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
    _validate_session_id(session_id)
    js_code = """
const a = __CLI__.args || {};
const res = { crossProbed: false, selected: false, selectedIds: [], selectedCount: 0, zoomAttempted: false, zoomed: false };
if ((a.components && a.components.length) || (a.pins && a.pins.length) || (a.nets && a.nets.length)) {
  res.crossProbed = Boolean(await eda.sch_SelectControl.doCrossProbeSelect(a.components, a.pins, a.nets, true, true));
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
if (a.zoom && (res.selectedCount > 0 || res.selected || res.crossProbed)) {
  res.zoomAttempted = true;
  try {
    res.zoomed = Boolean(await eda.dmt_EditorControl.zoomToSelectedPrimitives());
  } catch (e) {}
}
return res;
""".strip()
    groups = {"components": components, "pins": pins, "nets": nets, "primitiveIds": primitive_ids}
    groups = {key: [items] if isinstance(items, str) else items for key, items in groups.items()}
    total = sum(len(items or []) for items in groups.values())
    merged: dict[str, Any] = {"zoomAttempted": False}
    selected_ids: dict[str, None] = {}
    applied = 0
    batches = 0
    max_batches = 64
    max_chars = 6000

    def send(batch: dict[str, Any], count: int) -> None:
        nonlocal applied, batches
        batches += 1
        result = invoke(session_id, js_code, args=batch)
        if not isinstance(result, dict):
            return
        applied += count
        for flag in ("crossProbed", "selected", "zoomAttempted", "zoomed"):
            merged[flag] = bool(merged.get(flag) or result.get(flag))
        selected_ids.update(dict.fromkeys(result.get("selectedIds") or []))

    empty = {**dict.fromkeys(groups), "zoom": bool(zoom)}
    base_size = len(json.dumps(empty))
    batch = empty.copy()
    size, count = base_size, 0
    for key, items in groups.items():
        for item in items or []:
            if batches >= max_batches:
                break
            # Replacing null with [item] saves two characters besides the item itself.
            length = len(json.dumps(item, ensure_ascii=False).encode("utf-16-le")) // 2
            if base_size + length - 2 > max_chars:
                continue
            if size + length + (2 if batch[key] else -2) > max_chars:
                send(batch, count)
                batch, size, count = empty.copy(), base_size, 0
            size += length + (2 if batch[key] else -2)
            if batch[key] is None:
                batch[key] = []
            batch[key].append(item)
            count += 1
    if count and batches < max_batches:
        send(batch, count)
    return {**merged, "selectedIds": list(selected_ids), "selectedCount": len(selected_ids),
            "total_targets": total, "applied_targets": applied, "truncated": applied < total}
