"""基于 Python 标准库 http.server 的本地网页工作台服务（严禁拼接任何 HTML/CSS）。"""

from __future__ import annotations

import json
import mimetypes
import threading
import time
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from pinbridge_eda.eda_bridge import LcedaBridgeError
from pinbridge_eda.epro2_loader import Epro2FormatError
from pinbridge_eda.llm_client import LlmClientError
from pinbridge_eda.sch_render import cleanup_sch_view_sessions, resolve_sch_svg_file
from pinbridge_eda.web import service

STATIC_DIR = (Path(__file__).resolve().parent / "static").resolve()
_ALLOWED_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".md": "text/markdown; charset=utf-8",
}


class WorkbenchHTTPServer(ThreadingHTTPServer):
    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            service.cleanup_pcb_view_sessions()
            cleanup_sch_view_sessions()


class WorkbenchHandler(BaseHTTPRequestHandler):
    """处理纯 JSON API 请求与静态资源读取。"""

    server_version = "PinBridgeWorkbench/0.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_binary(self, status: int, content_type: str, data: bytes, filename: str) -> None:
        ascii_name = filename.encode("ascii", "ignore").decode("ascii").strip() or "pinbridge_export.zip"
        utf8_quoted = urllib.parse.quote(filename, safe="")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Content-Disposition",
            f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_quoted}',
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        encodings = [item.strip().lower() for item in (self.headers.get("Transfer-Encoding") or "").split(",")]
        if "chunked" in encodings:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(65537)
                if len(line) > 65536 or not line.endswith(b"\r\n"):
                    self.close_connection = True
                    raise ValueError("请求体分块格式错误")
                size_text = line[:-2].split(b";", 1)[0]
                if not size_text or any(c not in b"0123456789abcdefABCDEF" for c in size_text):
                    self.close_connection = True
                    raise ValueError("请求体分块格式错误")
                size = int(size_text, 16)
                total += size
                if total > 2 * 1024 * 1024:
                    self.close_connection = True
                    raise ValueError("请求体超过 2MB 上限")
                if size == 0:
                    while True:
                        trailer = self.rfile.readline(65537)
                        if not trailer or len(trailer) > 65536 or not trailer.endswith(b"\n"):
                            self.close_connection = True
                            raise ValueError("请求体分块格式错误")
                        if trailer in (b"\r\n", b"\n"):
                            break
                    break
                chunk = self.rfile.read(size)
                if len(chunk) != size or self.rfile.read(2) != b"\r\n":
                    self.close_connection = True
                    raise ValueError("请求体分块格式错误")
                chunks.append(chunk)
            raw = b"".join(chunks).decode("utf-8", errors="replace")
        else:
            length_raw = self.headers.get("Content-Length") or "0"
            try:
                length = int(length_raw)
            except ValueError:
                raise ValueError("无效的 Content-Length 请求头")
            if length > 2 * 1024 * 1024:
                raise ValueError("请求体超过 2MB 上限")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"请求 JSON 格式错误: {exc.msg}") from exc
        if not isinstance(data, dict):
            raise ValueError("请求体必须为 JSON 对象")
        return data

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        target = (STATIC_DIR / clean).resolve()
        if not target.is_relative_to(STATIC_DIR) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"资源不存在: /{clean}"})
            return

        ext = target.suffix.lower()
        ctype = _ALLOWED_MIME.get(ext) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _serve_pcb_svg(self, raw: str) -> None:
        self._serve_svg(raw, "/api/pcb-svg", service.resolve_pcb_svg_file)

    def _serve_svg(self, raw: str, prefix: str, resolve) -> None:
        route = urllib.parse.unquote(raw)
        parts = route.removeprefix(prefix + "/").split("/")
        forbidden = ("..", "\\", "%2e", "%2f", "%5c", "\x00")
        if (len(parts) != 2 or not all(parts)
                or any(s in path.lower() for path in (raw, route) for s in forbidden)):
            self._send_json(400, {"ok": False, "error": "非法路径请求"})
            return
        try:
            target, filename = resolve(*parts)
            data = target.read_bytes()
        except PermissionError:
            self._send_json(403, {"ok": False, "error": "禁止访问该文件"})
            return
        except (OSError, RuntimeError):
            self._send_json(404, {"ok": False, "error": "板图不存在或已过期"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox")
        self.send_header("Content-Disposition", f'inline; filename="{filename}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        raw = self.path.partition("?")[0]
        if raw == "/api/pcb-svg" or raw.startswith("/api/pcb-svg/"):
            self._serve_pcb_svg(raw)
            return
        if raw == "/api/sch-svg" or raw.startswith("/api/sch-svg/"):
            self._serve_svg(raw, "/api/sch-svg", resolve_sch_svg_file)
            return
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        try:
            if route == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            if route == "/api/status":
                qs = urllib.parse.parse_qs(parsed.query)
                probe_raw = str((qs.get("probe") or [""])[0]).strip().lower()
                probe_flag = probe_raw in {"1", "true", "yes"}
                self._send_json(HTTPStatus.OK, service.get_status(probe=probe_flag))
            elif route == "/api/convergence":
                query = urllib.parse.parse_qs(parsed.query)
                result = service.get_session_convergence(query.get("project_path", [""])[0])
                self._send_json(HTTPStatus.OK, result)
            elif route == "/api/models":
                self._send_json(HTTPStatus.OK, service.get_models_state())
            elif route.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"未知接口: {route}"})
            else:
                self._serve_static("index.html" if route == "/" else route)
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        try:
            body = self._read_json_body()
            if route.startswith("/api/gate/"):
                handler = {
                    "/api/gate/overview": service.gate_overview,
                    "/api/gate/requirements": service.gate_requirements,
                    "/api/gate/verify-evidence": service.gate_verify_evidence,
                    "/api/gate/run-stage": service.gate_run_stage,
                }.get(route)
                if handler is None:
                    self._send_json(404, {"ok": False, "error": "未知门禁接口"})
                    return
                try:
                    result = handler(**body)
                except (ValueError, FileNotFoundError, TypeError, RecursionError, Epro2FormatError):
                    self._send_json(400, {"ok": False, "error": "请检查工程、已存清单、报告 JSON 与门禁参数"})
                except PermissionError:
                    self._send_json(422, {"ok": False, "error": "请检查工程外存储目录与访问权限"})
                except Exception:
                    self._send_json(500, {"ok": False, "error": "离线门禁执行失败"})
                else:
                    self._send_json(200, result)
            elif route == "/api/pick-project":
                res = service.pick_project_dialog(mode=str(body.get("mode") or "dir"))
                self._send_json(HTTPStatus.OK, res)
            elif route == "/api/analyze":
                started = time.perf_counter()
                res = service.run_analyze(
                    str(body.get("project_path") or ""),
                    mcu_designator=body.get("mcu_designator") or None,
                    live=bool(body.get("live", False)),
                    session_id=body.get("session_id") or None,
                    clearance_mil=body.get("clearance_mil"),
                    min_power_mil=body.get("min_power_mil"),
                    min_signal_mil=body.get("min_signal_mil"),
                )
                try:
                    service.record_analysis_snapshot(body.get("project_path"), res,
                                                     layout_check=res.get("layout_check"),
                                                     elapsed_ms=(time.perf_counter() - started) * 1000)
                except Exception:
                    # Optional history must never prevent delivery of the analysis.
                    pass
                self._send_json(HTTPStatus.OK, res)
            elif route in {"/api/convergence", "/api/export-html-report"}:
                project = str(body.get("project_path") or "")
                params = {k: body.get(k) for k in ("clearance_mil", "min_power_mil", "min_signal_mil")}
                if route == "/api/convergence":
                    res = service.get_session_convergence(project, snapshots=body.get("snapshots"), **params)
                    self._send_json(HTTPStatus.OK, res)
                else:
                    filename, html_bytes = service.export_html_report_for_web(
                        project, board=body.get("board") or None,
                        mcu_designator=body.get("mcu_designator") or None, **params)
                    self._send_binary(HTTPStatus.OK, "text/html; charset=utf-8", html_bytes, filename)
            elif route == "/api/generate":
                raw_targets = body.get("llm_targets")
                llm_targets = [str(x) for x in raw_targets] if isinstance(raw_targets, list) else None
                res = service.run_generate(
                    str(body.get("project_path") or ""),
                    mcu_designator=body.get("mcu_designator") or None,
                    allow_warnings=bool(body.get("allow_warnings", False)),
                    use_llm=bool(body.get("use_llm", False)),
                    llm_targets=llm_targets,
                    hal_target=str(body.get("hal_target") or "generic"),
                )
                self._send_json(HTTPStatus.OK, res)
            elif route == "/api/export-zip":
                zip_name, zip_bytes = service.build_export_zip(body)
                self._send_binary(HTTPStatus.OK, "application/zip", zip_bytes, zip_name)
            elif route == "/api/advanced-feature":
                res = service.run_advanced_feature(
                    str(body.get("project_path") or ""),
                    feature_id=str(body.get("feature_id") or ""),
                    mcu_designator=body.get("mcu_designator") or None,
                )
                self._send_json(HTTPStatus.OK, res)
            elif route == "/api/diff":
                res = service.run_diff(
                    str(body.get("v1_path") or ""),
                    str(body.get("v2_path") or ""),
                    highlight=bool(body.get("highlight", False)),
                    session_id=body.get("session_id") or None,
                )
                self._send_json(HTTPStatus.OK, res)
            elif route == "/api/highlight":
                res = service.run_highlight(
                    components=body.get("components"),
                    pins=body.get("pins"),
                    nets=body.get("nets"),
                    session_id=body.get("session_id") or None,
                    project_path=body.get("project_path") or None,
                )
                self._send_json(HTTPStatus.OK, res)
            elif route == "/api/pin-overrides":
                raw_entries = body.get("entries")
                entries = raw_entries if isinstance(raw_entries, list) else []
                res = service.save_project_pin_overrides(
                    str(body.get("project_path") or ""),
                    entries=entries,
                    reset=bool(body.get("reset", False)),
                    mcu_designator=body.get("mcu_designator") or None,
                )
                self._send_json(HTTPStatus.OK, res)
            elif route in ("/api/layout-check", "/api/pcb/view"):
                res = service.run_layout_check(
                    str(body.get("project_path") or ""),
                    kind="pcb" if route == "/api/pcb/view" else str(body.get("kind") or "sch"),
                    clearance_mil=body.get("clearance_mil"),
                    min_power_mil=body.get("min_power_mil"),
                    min_signal_mil=body.get("min_signal_mil"),
                )
                self._send_json(HTTPStatus.OK, res)
            elif route == "/api/models":
                res = service.mutate_models(body)
                status = HTTPStatus.BAD_REQUEST if res.get("blocked_by_mismatch") else HTTPStatus.OK
                self._send_json(status, res)
            elif route == "/api/models/discover":
                res = service.discover_models_for_web(body)
                status = HTTPStatus.BAD_REQUEST if res.get("blocked_by_mismatch") else HTTPStatus.OK
                self._send_json(status, res)
            elif route == "/api/open-app-dir":
                client_ip = (self.client_address[0] or "").strip() if self.client_address else ""
                if client_ip not in {"127.0.0.1", "::1", "localhost"}:
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "仅允许本机回环地址打开程序目录"})
                    return
                res = service.open_app_dir()
                self._send_json(HTTPStatus.OK, res)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"未知接口: {route}"})
        except service.StaleAiArtifactError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "ok": False,
                    "code": exc.code,
                    "ai_cache_invalidated": True,
                    "error": str(exc),
                },
            )
        except Epro2FormatError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "code": exc.code, "error": str(exc)})
        except (ValueError, FileNotFoundError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        except (LcedaBridgeError, LlmClientError) as exc:
            self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})


def create_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """创建本地工作台 HTTP 服务实例；端口若被占用则向后自动探测。"""
    if port == 0:
        return WorkbenchHTTPServer((host, 0), WorkbenchHandler)

    last_err: OSError | None = None
    for offset in range(15):
        try:
            return WorkbenchHTTPServer((host, port + offset), WorkbenchHandler)
        except OSError as exc:
            last_err = exc
    raise OSError(f"无法在 {host}:{port}~{port + 14} 绑定本地服务端口: {last_err}")


def serve_workbench(
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> int:
    """启动本地网页工作台服务并阻塞监听。"""
    server = create_server(host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    print(f"PinBridge-EDA 本地工作台已启动: {url}")
    print("提示: 仅绑定本机回环地址，所有工程均在本地只读解析。按 Ctrl+C 停止服务。")

    if open_browser:
        timer = threading.Timer(0.4, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止 PinBridge-EDA 本地工作台。")
    finally:
        server.server_close()
    return 0
