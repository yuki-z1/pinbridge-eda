from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if importlib.util.find_spec("pinbridge_eda") is None:
    sys.path.insert(0, str(SRC))

import pinbridge_eda
from pinbridge_eda.web import service
from pinbridge_eda.web.server import create_server
from test_web_frontend_structure import app_script_names, node_workbench, read_workbench


class AnalysisServiceTest(unittest.TestCase):
    def test_live_drc_and_readonly_history(self):
        from pinbridge_eda.web import service

        analysis = {"project_root": "board", "project_health": {"has_schematics": True}}
        with (
            patch.object(service, "validate_project_path", return_value=Path("board")),
            patch.object(service, "analyze_project", return_value=analysis),
            patch.object(service, "list_sessions", return_value=[]),
            patch.object(service, "find_matching_session", return_value={"sessionId": "1"}),
            patch.object(service, "ensure_schematic_open", return_value={"opened": True}),
            patch.object(service, "fetch_netlist_and_drc") as fetch,
            patch.object(service, "record_recent_project", side_effect=PermissionError),
            patch.object(service, "load_recent_projects", side_effect=OSError),
            patch.object(service, "_web_layout_result", return_value={}),
            patch.object(service, "_resolve_client_sync_capability", return_value={}),
        ):
            for errors, count in [(["drc: timeout"], None), (["DRC failed"], None),
                                  (["netlist: timeout"], 0), ([], 0)]:
                fetch.return_value = {"errors": errors}
                result = service.run_analyze("board", live=True)
                self.assertTrue(result["ok"])
                self.assertIs(result["analysis"], analysis)
                self.assertEqual(result["recent_projects"], [])
                self.assertIn("recent_projects_warning", result)
                live = result["live"]
                self.assertEqual(live["errors"], errors)
                self.assertIs(live["drc_available"], count is not None)
                self.assertEqual(live["drc_violation_count"], count)


class WebServerTest(unittest.TestCase):

    def test_html_report_download(self):
        project = ROOT / "examples/04_pcb_layout_demo"
        status, headers, html = self._post_raw("/api/export-html-report", {"project_path": str(project)})
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertIn("attachment;", headers["content-disposition"])
        self.assertIn("_signoff_report.html", headers["content-disposition"])
        self.assertIn("签核报告", html.decode())
        self.assertNotIn(ROOT.name.encode(), html)

    def test_convergence_history_and_inline_svg(self):
        service.clear_session_snapshots()
        self.addCleanup(service.clear_session_snapshots)
        payload = {"project_path": str(ROOT / "examples/02_faulty_diagnostics_board")}
        route = "/api/convergence"
        self.assertEqual(json.loads(self._get(route)[2])["snapshot_count"], 0)
        for n in (1, 2):
            self.assertEqual(self._post_json("/api/analyze", payload)[0], 200)
            result = json.loads(self._get(route + "?" + urllib.parse.urlencode(payload))[2])
            self.assertEqual(result["snapshot_count"], n)
            self.assertEqual(result["available"], n == 2)
        self.assertIn("<svg", result["svg"])
        self.assertNotIn("xmlns", result["svg"])
        self.assertEqual(len(result["transitions"][0]["persisted"]), 10)
        self.assertEqual(self._post_json(route, payload)[1], result)
        self.assertNotIn(ROOT.name, json.dumps(result))

    def test_convergence_paths_and_bad_options(self):
        path = str(ROOT / "examples/01_normal_stm32_board")
        for snapshots in ([path], path, []):
            self.assertEqual(self._post_json("/api/convergence", {"snapshots": snapshots})[0], 400)
        status, result = self._post_json("/api/convergence", {"snapshots": [path, path]})
        self.assertEqual(status, 200)
        self.assertTrue(result["converged"])
        self.assertEqual(self._post_json("/api/export-html-report",
                                         {"project_path": path, "min_power_mil": -1})[0], 400)

    def test_history_failure_does_not_block_analysis(self):
        with patch.object(service, "record_analysis_snapshot", side_effect=RuntimeError):
            status, result = self._post_json("/api/analyze", {"project_path": str(ROOT / "examples/01_normal_stm32_board")})
        self.assertEqual(status, 200)
        self.assertIn("analysis", result)

    def test_session_window_isolated_and_bounded(self):
        self.addCleanup(service.clear_session_snapshots)
        for i in range(14):
            service.record_analysis_snapshot("one", {"project_name": "demo", "diagnostics": {}}, elapsed_ms=i)
        result = service.get_session_convergence("one")
        self.assertEqual(result["snapshot_count"], 12)
        self.assertEqual(result["snapshots"][0]["elapsed_ms"], 2)
        self.assertFalse(service.get_session_convergence("two")["available"])
        service.clear_session_snapshots("one")
        self.assertFalse(service.get_session_convergence("one")["available"])

    def _post_chunked(self, body):
        import socket
        import http.client
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            headers = b"POST /api/analyze HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: identity, ChUnKeD\r\nContent-Length: 1\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n"
            sock.sendall(headers + body)
            sock.shutdown(socket.SHUT_WR)
            response = http.client.HTTPResponse(sock)
            response.begin()
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_chunked_multiblock_unicode_and_content_length_priority(self):
        payload = json.dumps({"project_path": "测试板"}, ensure_ascii=False).encode("utf-8")
        cut = payload.index("测试".encode("utf-8")) + 1
        parts = (payload[:cut], payload[cut:cut + 1], payload[cut + 1:])
        wire = b"".join(("%X\r\n" % len(part)).encode("ascii") + part + b"\r\n" for part in parts) + b"0\r\n\r\n"
        with patch("pinbridge_eda.web.server.service.run_analyze", return_value={"ok": True}) as analyze:
            status, result = self._post_chunked(wire)
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertEqual(analyze.call_args.args[0], "测试板")

    def test_chunked_extension_and_trailer(self):
        payload = json.dumps({"project_path": str(ROOT / "examples/01_normal_stm32_board")}).encode("utf-8")
        wire = ("%X;ext=1\r\n" % len(payload)).encode("ascii") + payload + b"\r\n0\r\nX-Test: yes\r\n\r\n"
        status, result = self._post_chunked(wire)
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["analysis"]["layout_preview"]["components"]), 21)

    def test_chunked_cumulative_over_limit(self):
        wire = b"100000\r\n" + b"x" * (1024 * 1024) + b"\r\n100001\r\n"
        status, result = self._post_chunked(wire)
        self.assertEqual(status, 400)
        self.assertEqual(result["error"], "请求体超过 2MB 上限")

    def test_chunked_malformed_and_truncated(self):
        for wire in (b"xyz\r\n", b"8\r\nabc", b"3\r\nabcXX", b"0\r\ntrailer"):
            with self.subTest(wire=wire):
                status, result = self._post_chunked(wire)
                self.assertEqual(status, 400)
                self.assertEqual(result["error"], "请求体分块格式错误")
    def test_live_analysis_requires_project_session_and_open_page(self):
        from pinbridge_eda.web import service

        board = ROOT / "examples/01_normal_stm32_board"
        sessions = [{"sessionId": "home", "path": None},
                    {"sessionId": "other", "path": "other/project.eprj3"},
                    {"sessionId": "board", "path": str(board)}]
        with (
            patch.object(service, "list_sessions", return_value=sessions),
            patch.object(service, "ensure_schematic_open", return_value={"opened": False}) as page,
            patch.object(service, "fetch_netlist_and_drc", return_value={"netlist": "data"}) as fetch,
        ):
            live = service.run_analyze(str(board), live=True)["live"]
            page.assert_called_once_with("board")
            self.assertTrue(live["errors"])
            self.assertNotIn("component_count", live)
            fetch.assert_not_called()
            for flag in ("alreadyOpen", "opened"):
                page.return_value = {flag: True}
                live = service.run_analyze(str(board), live=True, session_id="board")["live"]
                self.assertTrue(live["has_netlist"])
            self.assertEqual(fetch.call_count, 2)
            with self.assertRaises(service.LcedaBridgeError):
                service.run_analyze(str(board), live=True, session_id="home")
            del sessions[1:]
            with self.assertRaises(service.LcedaBridgeError):
                service.run_analyze(str(board), live=True)

    def test_saved_key_bound_to_origin(self):
        from pinbridge_eda.web import service

        existing = {"id": "one", "base_url": "https://example.test/v1", "api_key": "fixture"}
        with (
            patch.object(service, "load_models_store", return_value={"configured": [existing]}),
            patch.object(service, "discover_models", return_value={}) as discover,
            patch.object(service, "save_models_store") as save,
        ):
            for action in (service.discover_models_for_web, service.mutate_models):
                for key in ("", "••••"):
                    for url in ("https://other.test", "http://example.test", "https://example.test:9999"):
                        with self.assertRaisesRegex(ValueError, "API 地址已变更"):
                            action({"id": "one", "api_key": key, "base_url": url})
            discover.assert_not_called()
            save.assert_not_called()
            service.discover_models_for_web({"id": "one", "base_url": "HTTPS://EXAMPLE.TEST/v2"})
            self.assertEqual(discover.call_args.args[1], "fixture")

    def test_non_project_file_rejected_before_parent_scan(self):
        from pinbridge_eda.web.service import validate_project_path

        folder = Path(self._tmp.name)
        (folder / "board.eprj3").touch()
        ordinary = folder / "notes.txt"
        ordinary.touch()
        with self.assertRaisesRegex(ValueError, "不支持的工程文件类型"):
            validate_project_path(str(ordinary))

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("PINBRIDGE_HOME")
        os.environ["PINBRIDGE_HOME"] = str(Path(self._tmp.name) / "pinbridge_home")

        # 默认屏蔽宿主机真实 lceda-pro 客户端探测，避免离线单测误拉外部 GUI 进程；
        # 需测试客户端联调分支的用例在方法内通过 with patch(...) 显式覆盖。
        for target in (
            "pinbridge_eda.web.service.find_lceda_cli",
            "pinbridge_eda.cli_probe.find_lceda_cli",
            "pinbridge_eda.eda_bridge.find_lceda_cli",
        ):
            p = patch(target, return_value=None)
            p.start()
            self.addCleanup(p.stop)

        self.server = create_server("127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2)
        if self._old_home is None:
            os.environ.pop("PINBRIDGE_HOME", None)
        else:
            os.environ["PINBRIDGE_HOME"] = self._old_home
        self._tmp.cleanup()

    def _get(self, path: str) -> tuple[int, str, bytes]:
        req = urllib.request.Request(f"{self.base_url}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()

    def _post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()
            return exc.code, body

    def _post_raw(self, path: str, payload: dict) -> tuple[int, dict[str, str], bytes]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, headers, resp.read()

    def _pcb_project(self, silk=True):
        def row(kind, key, **data):
            return json.dumps(dict(type=kind, id=key, ticket=1)) + "||" + json.dumps(data) + "|"

        root = Path(self._tmp.name) / "synthetic"
        (root / "sch/main").mkdir(parents=True)
        (root / "pcb").mkdir()
        (root / "demo.eprj3").write_text('{"profile":{}}')
        (root / "sch/main/s.esch2").write_text(row("DOCHEAD", "s", docType="SCH_PAGE", uuid="s"))
        rows = [row("DOCHEAD", "b", docType="PCB", uuid="b"),
                row("PAD", "p", num="1", centerX=20, centerY=20, layerId=1,
                    defaultPad=dict(padType="RECT", width=30, height=20))]
        if silk:
            rows.append(row("LINE", "l", layerId=3, startX=0, endX=50, startY=20, endY=20, width=2))
        (root / "pcb/b.epcb2").write_text("\n".join(rows))
        return {"project_path": str(root), "kind": "pcb"}

    def _sch_project(self):
        root = Path(self._tmp.name) / "schematic"
        page = root / "sch/main/pages.esch2"
        page.parent.mkdir(parents=True)
        (root / "demo.eprj3").write_text("{}", encoding="utf-8")
        rows = []

        def record(kind, key, **data):
            header = dict(type=kind, id=key, ticket=len(rows) + 1)
            rows.append(json.dumps(header) + "||" + json.dumps(data) + "|")

        record("DOCHEAD", "frame", docType="SYMBOL", uuid="frame")
        record("META", "meta", docType=20, title="Drawing-Symbol_A4")
        for n in range(1, 4):
            record("DOCHEAD", f"page{n}", docType="SCH_PAGE", uuid=f"page{n}")
            record("META", "meta", title=f"接口 {n}")
            record("COMPONENT", "border", x=0, y=0, attrs={"Symbol": "frame"})
            record("COMPONENT", "r", x=1520, y=450, designator=f"R{n}", attrs={"Footprint": "R0603"})
            for label, x in (("A", 50), ("B", 55)):
                record("COMPONENT", label, x=x, y=50, attrs={"Global Net Name": f"{label}{n}"})
        page.write_text("\n".join(rows), encoding="utf-8")
        return {"project_path": str(root), "kind": "sch"}

    def _get_sch_svg(self, url):
        with urllib.request.urlopen(self.base_url + url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get_content_type(), "image/svg+xml")
            self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(resp.headers["Cache-Control"], "no-store")
            self.assertEqual(resp.headers["Content-Security-Policy"],
                             "default-src 'none'; style-src 'unsafe-inline'; sandbox")
            root = ET.fromstring(resp.read())
            self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
            return root

    def test_sch_three_page_svg_endpoints(self):
        status, body = self._post_json("/api/layout-check", self._sch_project())
        self.assertEqual(status, 200)
        view = body["sch_view"]
        self.assertTrue(view["ok"] and view["has_schematics"])
        self.assertEqual(len(view["sheets"]), 3)
        for i, sheet in enumerate(view["sheets"]):
            n = i + 1
            self.assertEqual((sheet["sheet_index"], sheet["page_number"], sheet["title"]), (i, n, f"接口 {n}"))
            self.assertEqual(sheet["filename"], f"sch_overview_p{n}.svg")
            self.assertEqual(sheet["overview_url"], f"/api/sch-svg/{view['session_token']}/{sheet['filename']}")
            self.assertTrue({"bounds", "frame_bounds", "issue_count"} <= sheet.keys())
            self.assertEqual([sheet["stats"][k] for k in ("components", "pins", "wires", "ports")], [1, 0, 0, 2])
            svg = self._get_sch_svg(sheet["overview_url"])
            self.assertIn(sheet["title"], " ".join(svg.itertext()))

    def test_sch_cards_use_first_crop_per_rule(self):
        status, body = self._post_json("/api/layout-check", self._sch_project())
        self.assertEqual(status, 200)
        items = {it["id"]: it for it in body["items"]}
        view = body["sch_view"]
        for key, rule in (("sch_overlap", "SCH_SYMBOL_OVERLAP"), ("sch_out_of_frame", "SCH_OUT_OF_FRAME")):
            item = items[key]
            self.assertEqual(item["rule"], rule)
            matches = [c for c in view["crops"] if c["code"] == rule]
            self.assertEqual([c["sheet_index"] for c in matches], [0, 1, 2])
            crop = matches[0]
            self.assertTrue({"summary", "index", "tag", "filename", "bbox", "view_bbox"} <= crop.keys())
            self.assertEqual(item["crop_image_url"], crop["url"])
            self.assertTrue(item["crop_region"]["marker"])
            self.assertIsNone(item["crop_svg"])
            svg = self._get_sch_svg(item["crop_image_url"])
            self.assertIn(f"#{crop['index']}", " ".join(svg.itertext()))

    def test_sch_render_failure_preserves_coordinate_cards(self):
        payload = self._sch_project()
        with patch("pinbridge_eda.web.services.analysis_pcb.render_sch_for_web_session",
                   side_effect=OSError(payload["project_path"])):
            status, body = self._post_json("/api/layout-check", payload)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIs(body["sch_view"]["ok"], False)
        self.assertIn("坐标初筛", body["sch_view"]["warnings"][0])
        self.assertNotIn(self._tmp.name, str(body))
        item = next(it for it in body["items"] if it["id"] == "sch_overlap")
        self.assertIsNone(item["crop_image_url"])
        self.assertIsNone(item["crop_svg"])
        self.assertTrue(item["crop_region"]["marker"])

    def test_sch_active_model_vision_states(self):
        from pinbridge_eda.llm_client import PROVIDER_PRESETS

        payload = self._sch_project()
        for preset, expected in (("aliyun_qwen", True), ("deepseek", False), ("custom", "unknown")):
            model = PROVIDER_PRESETS.get(preset, {}).get("default_model", "custom-test")
            store = dict(active=dict(id="id1", model=model),
                         configured=[dict(id="id1", preset=preset, models=[model], default_model=model)])
            with self.subTest(preset=preset), patch.object(service, "load_models_store", return_value=store):
                status, body = self._post_json("/api/layout-check", payload)
                self.assertEqual(status, 200)
                view = body["sch_view"]
                review = view["visual_review"]
                self.assertEqual((review["provider_id"], review["model"]), (preset, model))
                self.assertEqual(review["supports_vision"], expected)
                for obj in (view, review):
                    self.assertIs(obj["visual_review_executed"], False)
                    self.assertEqual(obj["visual_review_status"], "not_executed")

    def test_pcb_render_failure_contract(self):
        from pinbridge_eda.web import service

        payload = self._pcb_project()
        for endpoint in ("/api/analyze", "/api/layout-check"):
            for failure in (dict(side_effect=RuntimeError("private")),
                            dict(return_value=service._empty_layout({"model": "X"}, ["detail"]))):
                with patch.object(service, "_run_pcb_layout_for_web", **failure):
                    status, body = self._post_json(endpoint, payload)
                self.assertEqual(status, 200)
                layout = body["layout_check"]
                self.assertTrue(layout["render_failed"])
                self.assertTrue(layout["has_pcb"])
                self.assertFalse(layout["pcb_skipped"])
                self.assertIsNone(layout["overview_url"])
                self.assertEqual(layout["error_message"], "PCB 图面生成失败，已降级跳过渲染（原工程含 PCB，请人工复核）。")
                self.assertTrue(layout["warnings"])
                if "return_value" in failure:
                    self.assertIn("detail", layout["warnings"])
                    self.assertEqual(layout["visual_review"]["model"], "X")
                for obj in (layout, layout["visual_review"]):
                    self.assertFalse(obj["visual_review_executed"])
                    self.assertEqual(obj["visual_review_status"], "not_executed")
                if endpoint.endswith("layout-check"):
                    self.assertEqual(body["items"], [])

    def test_concurrent_config_updates_and_atomic_failure(self):
        from concurrent.futures import ThreadPoolExecutor
        from pinbridge_eda.web import service, storage

        start = threading.Barrier(8)

        def save(i):
            start.wait(timeout=5)
            service.mutate_models(dict(action="save", kind="custom", custom_id=f"model-{i}",
                                       api_key=os.urandom(8).hex(), base_url="https://example.invalid",
                                       models=[str(i)]))

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(save, range(8)))
            list(pool.map(storage.record_recent_project, [{"path": "first"}, {"path": "second"}]))
        self.assertEqual({m["preset"] for m in storage.load_models_store()["configured"]},
                         {f"model-{i}" for i in range(8)})
        self.assertEqual({r["path"] for r in storage.load_recent_projects()}, {"first", "second"})
        path = storage.get_data_dir() / "web_models.json"
        original = path.read_bytes()
        files = set(path.parent.iterdir())
        with patch.object(storage.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            storage._write_json(path, {})
        self.assertEqual(original, path.read_bytes())
        self.assertEqual(files, set(path.parent.iterdir()))

    def _run_workbench_in_node(self, checks):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("Node unavailable")
        js = read_workbench(get=self._get)
        self.assertIn("  init();", js)
        script = node_workbench(js, r"""
const assert = require("node:assert/strict");
const nodes = {}, timers = [], notices = [];
const element = () => ({
  classList:{toggle(){},add(){},remove(){}}, querySelectorAll(){return [];},
  querySelector(){return null;},
  addEventListener(type, fn){this[type]=fn;},
  setAttribute(k,v){this[k]=v;}, removeAttribute(k){delete this[k];},
  get outerHTML(){return this.innerHTML;}
});
globalThis.document = {createElement:element, getElementById:id => nodes[id] ||= element(), addEventListener(){}};
globalThis.setTimeout = fn => timers.push(fn);
renderTop = renderCodePage = () => {};
toast = msg => notices.push(msg);
const result = name => ({analysis:{project_name:name,project_health:{has_schematics:true}}});
""" + checks)
        subprocess.run([node, "-"], input=script, encoding="utf-8", check=True, timeout=10)

    def _run_sch_layout_in_node(self, checks):
        status, data = self._post_json("/api/layout-check", self._sch_project())
        self.assertEqual(status, 200)
        self._run_workbench_in_node("S.layData = " + json.dumps(data) + ";\n" + r"""
const box = $("layBox"), view = S.layData.sch_view;
bindDiffLayoutEvents();
const click = (attr, value) => box.click({target:{
  closest:selector => selector === "["+attr+"]" ? {getAttribute:k => k === attr ? String(value) : null} : null
}});
renderLayoutPage();
""" + checks)

    def test_sch_page_and_zoom_in_node(self):
        self._run_sch_layout_in_node(r"""
assert.match(box.innerHTML, /id="schPreviewPanel" data-role="sch-preview-panel"/);
assert.match(box.innerHTML, /id="schSheetBar"/);
assert.equal(box.innerHTML.match(/data-sch-sheet=/g).length, 3);
assert.equal(box.innerHTML.match(/class="sch-sheet-pill"/g).length, 3);
assert.match(box.innerHTML, /data-sch-sheet="0" aria-pressed="true"/);
const src = () => box.innerHTML.match(/id="schSvgImg"[^>]*src="([^"]+)"/)[1];
assert.equal(src(), view.sheets[0].overview_url);
assert.match(box.innerHTML, /器件 1 · 引脚 0 · 导线 0 · 端口 2/);
let focus, scroll, renders = 0;
const render = renderLayoutPage;
renderLayoutPage = () => { renders++; render(); };
box.querySelector = selector => selector === ".sch-stage-scroll" ?
  {scrollTo:(x,y) => scroll = [x,y]} : {focus:opts => focus = [selector,opts]};
const wrap = $("schSvgImg").parentNode = {style:{}, classList:{toggle(k,v){this[k]=v;}}};
$("schSvgImg").closest = () => box.querySelector(".sch-stage-scroll");
assert.equal(S.schFit, true);
assert.equal($("schZoomLabel").textContent, "适应");
assert.match(box.innerHTML, /新窗口看大图.*全屏查看/);
function zoom(action, percent) {
  const before = renders;
  click("data-sch-zoom", action);
  assert.equal(renders, before);
  assert.equal(S.schZoom, percent / 100);
  assert.equal(wrap.style.width, percent+"%");
  assert.equal(S.schFit, action === "reset");
  assert.equal(wrap.classList["is-fit"], S.schFit);
  assert.equal($("schZoomLabel").textContent, S.schFit ? "适应" : percent+"%");
  assert.equal($("btnSchZoomOut").disabled, percent === 20);
  assert.equal($("btnSchZoomIn").disabled, percent === 300);
}
zoom("in", 125);
click("data-sch-sheet", 2);
assert.equal(S.schSheetIdx, 2);
assert.equal(src(), view.sheets[2].overview_url);
assert.match(box.innerHTML, /data-sch-sheet="2" aria-pressed="true"/);
assert.match(box.innerHTML, /第 3\/3 页/);
assert.deepEqual(focus, ['[data-sch-sheet="2"]', {preventScroll:true}]);
assert.equal(wrap.style.width, "100%");
assert.equal(S.schFit, true);
zoom("out", 75);
zoom("out", 50);
zoom("out", 25);
zoom("out", 20);
zoom("out", 20);
for (let n=25; n<=300; n+=25) zoom("in", n);
zoom("in", 300);
zoom("reset", 100);
assert.deepEqual(scroll, [0,0]);
let prevented = 0;
const stage = {dataset:{viewer:"sch"},scrollWidth:600,clientWidth:300,scrollLeft:10,scrollTop:20,
  classList:element().classList, setPointerCapture(id){this.capture=id;},scrollTo(x,y){scroll=[x,y];}};
const event = {target:{closest:() => stage},deltaY:-1,preventDefault(){prevented++;}};
box.wheel(event);
assert.deepEqual([prevented,S.schFit], [0,true]);
box.wheel({...event,ctrlKey:true});
assert.deepEqual([prevented,S.schZoom,S.schFit], [1,1.25,false]);
box.pointerdown({...event,button:0,pointerId:1,clientX:60,clientY:80});
assert.equal(stage.capture,1);
box.pointermove({pointerId:1,clientX:30,clientY:40});
assert.deepEqual(scroll,[40,60]);
box.pointerup({pointerId:1});
zoom("reset", 100);
zoom("out", 75);
view.session_token = "new";
renderLayoutPage();
assert.deepEqual([S.schViewToken, S.schSheetIdx, S.schZoom], ["new",0,1]);
assert.equal(src(), view.sheets[0].overview_url);
click("data-sch-sheet", 1);
zoom("in", 125);
resetPcbView();
assert.deepEqual([S.schViewToken, S.schSheetIdx, S.schZoom], [null,0,1]);
renderLayoutPage();
view.sheets = view.sheets.slice(0,1);
view.sheets[0].title = "<test>";
S.schSheetIdx = 2;
renderLayoutPage();
assert.equal(S.schSheetIdx, 0);
assert.match(box.innerHTML, /sch-sheet-single.*P1 · &lt;test&gt;.*器件 1 · 导线 0 · 端口 2/);
assert.doesNotMatch(box.innerHTML, /data-sch-sheet=|<test>/);
""")

    def test_sch_crop_priority_and_fallback_in_node(self):
        self._run_sch_layout_in_node(r"""
for (const id of ["sch_overlap","sch_out_of_frame"]) {
  const item = S.layData.items.find(it => it.id === id);
  click("data-shot", id);
  assert.ok(box.innerHTML.includes('<img src="' + item.crop_image_url + '"'));
  assert.match(box.innerHTML, /class="crop-badge real">原理图局部裁剪</);
  assert.doesNotMatch(box.innerHTML, /crop-marker/);
  item.crop_image_url = null;
  renderLayoutPage();
  assert.match(box.innerHTML, /局部坐标视口.*<svg .*局部真实坐标视口.*crop-marker/);
  assert.doesNotMatch(box.innerHTML, /原理图局部裁剪|crop_sch_/);
  click("data-shot", id);
}
S.layData.sch_view = {ok:false,warnings:["<img> 渲染失败"]};
click("data-shot", "sch_overlap");
assert.match(box.innerHTML, /&lt;img&gt; 渲染失败.*lay-grid.*crop-marker/);
assert.doesNotMatch(box.innerHTML, /<img|schPreviewPanel/);
""")

    def test_sch_vision_banner_in_node(self):
        self._run_sch_layout_in_node(r"""
const el = element();
for (const capability of [true, false, "unknown"]) {
  view.visual_review = {model:"<model>", supports_vision:capability};
  const tone = capability === true ? "info" : "warn";
  const banner = renderVisionNoticeBanner(view, el);
  assert.equal(el.className, "pcb-vision-banner "+tone);
  assert.equal(el["data-vision-state"], tone);
  assert.equal(el["data-visual-review-executed"], "false");
  assert.match(banner, /&lt;model&gt;.*离线原理图 SVG 渲染与坐标初筛.*未执行 AI 实图视觉复核.*导出给多模态 AI 审图/);
  assert.equal(banner.includes("data-pcb-go-model"), tone === "warn");
  renderLayoutPage();
  assert.ok(box.innerHTML.startsWith(banner));
  assert.equal(renderVisionNoticeBanner({...view, visual_review_executed:true}, el), "");
  assert.equal(renderVisionNoticeBanner({...view, sheets:[]}, el), "");
  const pcb = renderVisionNoticeBanner({...view, has_pcb:true}, el);
  assert.match(pcb, /\.epcb2/);
  assert.doesNotMatch(pcb, /原理图/);
}
""")

    def test_pcb_notices_in_node(self):
        self._run_workbench_in_node(r"""
function diagnostics(pcb, why = "网络差异", code = "PCB_NET_MISMATCH") {
  S.analyzeData = result("board");
  S.analyzeData.analysis.pcb_consistency = pcb;
  S.analyzeData.diagnostics_cards = [{code, why, severity:"warn", id:"diag_1"}];
  renderCheckPage();
  return $("diagList").innerHTML;
}
const pcb = {mismatches_total:23, mismatches_shown:10, mismatches_truncated:true,
  mismatch_count:2, mismatches:[{},{}]};
assert.match(diagnostics(pcb), /共 23 处引脚网络差异，当前展示前 10 处（已截断）/);
assert.doesNotMatch(diagnostics({...pcb, mismatches_truncated:false}), /截断/);
assert.doesNotMatch(diagnostics(pcb, "其他问题", "OTHER"), /截断/);
const summary = "引脚网络不匹配 23 处（已截断，展示前 10 处）";
assert.equal(diagnostics({...pcb, summary_zh:summary}, summary).split("截断").length, 2);
assert.match(diagnostics({mismatch_count:5, mismatches:[{},{}]}), /共 5 处.*前 2 处（已截断）/);
assert.doesNotMatch(diagnostics({mismatch_count:2, mismatches:[{},{}]}), /截断/);
assert.doesNotMatch(diagnostics(undefined), /截断/);
assert.match(diagnostics({...pcb, mismatches_total:"<x>", mismatches_shown:"<y>"}), /&lt;x&gt;.*&lt;y&gt;/);

S.layKind = "pcb";
S.layOn = true;
const demo = "04_pcb_layout_demo";
const notice = "轻量合成演示样例（仅用于验证 2D 渲染与排版规则，非客户端原生导出）";
$("pcbSvgImg").parentNode = {style:{},classList:element().classList};
function checkDemo(path, name, root, visible) {
  S.projectPath = path;
  S.analyzeData = result(name);
  S.analyzeData.analysis.project_root = root;
  S.layData = {layout_check:{has_pcb:true, overview_url:"board.svg"}};
  S.analyzeData.layout_check = S.layData.layout_check;
  renderPcbLayoutPanel();
  renderLayoutPage();
  for (const id of ["pcbPanelContent","layBox"]) {
    assert.equal($(id).innerHTML.includes(notice), visible, id);
    assert.match($(id).innerHTML, /board\.svg/);
  }
}
checkDemo("examples\\" + demo + "\\", "board", "", true);
checkDemo("examples/other", "other", "", false);
checkDemo("", demo, "", true);
checkDemo("", "board", "examples/" + demo, true);
checkDemo("examples/" + demo + "_copy", "board", "", false);
const layout = S.analyzeData.layout_check;
bindCheckEvents();
S.analyzeData.repair_brief = {p0_count:1,p1_count:2};
renderCheckPage();
assert.match($("heroChips").innerHTML,/原理图网表 0 告警.*chip bad.*PCB 阻断 P0 1 项 · P1 2 项/);
assert.equal($("diagCount").textContent,"原理图 0 条 · PCB P0 1 项 / P1 2 项");
assert.match($("diagList").innerHTML,/PCB 检出 1 项 P0 阻断 \/ 2 项 P1 风险/);
assert.doesNotMatch($("diagList").innerHTML,/没有发现问题/);
S.layKind = "sch";
goPage = page => assert.equal(page,"layout");
$("diagList").click({target:{closest:key=>key==="[data-open-pcb]"}});
assert.equal(S.layKind,"pcb");
S.analyzeData.repair_brief = {p0_blockers:[{source:"l4_constraints"}],p1_warnings:[{source:"pcb_layout"}]};
renderCheckPage();
assert.match($("heroChips").innerHTML,/chip warn.*PCB 风险 P0 0 项 · P1 1 项/);
delete S.analyzeData.repair_brief;
layout.issues = [{severity:"warning"}];
layout.deep_check = {issues:[{severity:"error"}]};
renderCheckPage();
assert.equal($("diagCount").textContent,"原理图 0 条 · PCB P0 1 项 / P1 1 项");
S.analyzeData.analysis.pcb_skipped = true;
renderCheckPage();
assert.doesNotMatch($("heroChips").innerHTML,/PCB 阻断/);
S.analyzeData.analysis.pcb_skipped = false;
layout.deep_check = null;
layout.issues = [];
renderCheckPage();
assert.match($("heroChips").innerHTML,/未发现电路风险/);
assert.match($("diagList").innerHTML,/没有发现问题/);
bindDiffLayoutEvents();
const lay = $("layBox"), home = $("pcbPanelContent"), controls = {};
lay.querySelector = key => controls[key] ||= element();
renderLayoutPage();
assert.match(lay.innerHTML,/data-lay-pcb-zoom="out".*新窗口看大图.*全屏查看.*data-lay-pcb-img/);
assert.doesNotMatch(lay.innerHTML,/id="pcbSvgImg"/);
assert.match(home.innerHTML,/id="btnPcbZoomReset".*新窗口看大图.*全屏查看/);
lay.click({target:{closest:key=>key==="[data-lay-pcb-zoom]"?{getAttribute:()=>"in"}:null}});
assert.deepEqual([S.layPcbZoom,S.layPcbFit,S.pcbFit],[1.25,false,true]);
home.click({target:{closest:()=>({dataset:{pcbZoom:"out"},getAttribute:()=>null})}});
assert.deepEqual([S.layPcbZoom,S.pcbZoom,S.pcbFit],[1.25,0.75,false]);
let opened, full = 0;
const panel = {};
window.open = (...args) => {opened=args;};
Object.assign($("pcbSvgImg"),{src:"board.svg",closest:()=>panel});
const action = pcbZoom => home.click({target:{closest:()=>({dataset:{pcbZoom},getAttribute:()=>null})}});
action("full");
assert.deepEqual(opened,["board.svg","_blank","noopener"]);
panel.requestFullscreen = () => {full++;};
opened=null;
action("full");
assert.equal(full,1);
assert.equal(opened,null);
action("open");
assert.deepEqual(opened,["board.svg","_blank","noopener"]);
""")

    def test_workbench_state_in_node(self):
        contract = (SRC / "pinbridge_eda/web/static/UI_CONTRACT.md").read_text("utf-8")
        for hook in ("#btnExportSingle", "#btnExportZip", "render_failed", "error_message"):
            self.assertIn(hook, contract)
        for hook in ("#btnDl", "#uncfgList"):
            self.assertNotIn(hook, contract)
        self._run_workbench_in_node(r"""
(async () => {
  let resolveOld, rejectOld, finishGen;
  Api.generate = p => Promise.resolve({name:p});
  Api.analyze = () => new Promise(resolve => resolveOld = resolve);
  const old = loadProject("same");
  Api.analyze = () => new Promise((_,reject) => rejectOld = reject);
  const bad = loadProject("bad");
  Api.analyze = p => Promise.resolve(result(p));
  Api.generate = () => new Promise(resolve => finishGen = resolve);
  const partial = loadProject("other");
  await Promise.resolve();
  S.status = {eda:{cli_found:true,connected:true}};
  assert.equal(getEdaSyncAvailability().canAutoSync,false);
  Api.generate = p => Promise.resolve({name:p});
  const render = renderCheckPage;
  renderCheckPage = () => {};
  await loadProject("same");
  resolveOld(result("stale")); rejectOld(Error("stale")); finishGen({name:"stale"});
  await Promise.all([old,bad,partial]);
  assert.equal(S.analyzeData.analysis.project_name,"same");
  assert.equal(S.generateData.name,"same");
  assert.equal(S.checkDone,true);
  assert.deepEqual(notices,[]);
  Api.analyze = () => new Promise(resolve => resolveOld = resolve);
  const pendingCheck = runCheckAnimated();
  Api.analyze = p => Promise.resolve(result(p));
  await loadProject("latest");
  resolveOld(result("stale"));
  await pendingCheck;
  assert.equal(S.analyzeData.analysis.project_name,"latest");
  assert.equal(S.generateData.name,"latest");
  await runCheckAnimated();
  timers.pop()();
  renderCheckPage = render;
  function dirty() {
    Object.assign(S,{locateId:"a",locatePart:"U1",layData:{},layOpen:{a:true}});
    $("canvasBox").innerHTML = $("diagList").innerHTML = "old";
  }
  function cleared() {
    assert.deepEqual([S.locateId,S.locatePart,S.layData,S.layOpen],[null,null,null,{}]);
    assert.notEqual($("canvasBox").innerHTML,"old");
    assert.notEqual($("diagList").innerHTML,"old");
    assert.equal(getEdaSyncAvailability().canManualSync,false);
  }
  dirty();
  Api.generate = () => Promise.reject(Error("failure"));
  const failed = loadProject("new");
  cleared();
  await Promise.resolve();
  assert.equal(getEdaSyncAvailability().canAutoSync,false);
  dirty();
  await failed;
  timers.forEach(fn => fn());
  cleared();
  assert.equal(S.checkDone,false);
  assert.equal(S.analyzeData,null);
  assert.equal(S.generateData,null);
  assert.deepEqual(notices,["failure"]);
  const layout = {render_failed:true,has_pcb:true,pcb_skipped:false,
    error_message:"failure",warnings:["<detail>"]};
  S.analyzeData = S.layData = {layout_check:layout};
  S.layKind = "pcb"; S.layOn = true; S.page = "layout";
  S.modelsState = {active_vision:{model:"X",supports_vision:false}};
  Api.getStatus = async () => ({ok:true,active_vision:{model:"Y",supports_vision:true}});
  refreshEdaStatus(true);
  await Promise.resolve();
  assert.equal(getCurrentVisionInfo(layout).model,"Y");
  assert.equal($("pcbVisionBanner")["data-vision-state"],"info");
  assert.equal($("pcbPanelBadge").textContent,"渲染失败");
  assert.equal($("pcbPanelBadge").className,"chip warn");
  for (const node of [$("pcbPanelContent"),$("layBox")]) {
    assert.match(node.innerHTML,/failure/);
    assert.match(node.innerHTML,/&lt;detail&gt;/);
  }
  mergeLlmGenerateResult({active_model:{model:"X"},artifacts:{board_pins_h:"h",report_md:"r"}},["pins","report"]);
  mergeLlmGenerateResult({llm:{model:"Y"},artifacts:{board_pins_h:"wrong",bringup_test_c:"c"}},["bringup"]);
  S.fileViewMode = {pins:"llm",bringup:"llm",report:"llm"};
  const files = collectExportableFiles();
  assert.deepEqual(files.map(f=>[f.content,f.sourceModel,f.sourceBatch]),[["h","X",1],["c","Y",2],["r","X",1]]);
  assert.equal(getActiveViewLabel("pins"),"X");
  assert.match(computePackZipLabel(files),/X.*Y/);
  assert.match(computePackZipLabel(files.concat({isLlm:false})),/X.*Y/);
  // 蓝图 #14 (前端竞态): diffSeq / layoutSeq 阻止旧响应覆盖新状态
  S.v1Path = "v1A"; S.v2Path = "v2A";
  let resolveOldDiff, resolveOldLayout;
  Api.diff = () => new Promise(resolve => resolveOldDiff = resolve);
  const oldDiff = runDiffNow();
  S.v1Path = "v1B"; S.v2Path = "v2B";
  Api.diff = () => Promise.resolve({has_semantic_changes:true,v2_project:"latestB"});
  await runDiffNow();
  resolveOldDiff({has_semantic_changes:false,v2_project:"staleA"});
  await oldDiff;
  assert.equal(S.diffData.v2_project,"latestB");
  S.projectPath = "projX"; S.layKind = "pcb"; S.layOn = true; S.projectLoading = false;
  S.analyzeData = {analysis:{project_name:"projX"}};
  Api.layoutCheck = () => new Promise(resolve => resolveOldLayout = resolve);
  const oldLayout = refreshLayoutCheck();
  Api.layoutCheck = () => Promise.resolve({ok:true,tag:"newLay"});
  await refreshLayoutCheck();
  resolveOldLayout({ok:true,tag:"staleLay"});
  await oldLayout;
  assert.equal(S.layData.tag,"newLay");
})().catch(err => { console.error(err); process.exitCode=1; });
""")

    def test_pcb_svg_endpoints(self):
        payload = self._pcb_project()
        for endpoint in ("/api/analyze", "/api/layout-check"):
            status, body = self._post_json(endpoint, payload)
            self.assertEqual(status, 200, body.get("error"))
            lc = body["layout_check"]
            self.assertTrue(lc["has_pcb"], lc)
            self.assertFalse(lc["pcb_skipped"])
            self.assertNotIn(self._tmp.name, str(lc))
            self.assertNotIn("pinbridge_pcb_", str(lc))
            self.assertNotIn("overview_svg", lc)
            crop, = lc["crops"]
            self.assertNotIn("path", crop)
            self.assertEqual(lc["issues"][0]["crop_url"], crop["url"])
            if endpoint == "/api/layout-check":
                self.assertEqual(body["items"][0]["crop_image_url"], crop["url"])
            for url in (lc["overview_url"], crop["url"]):
                with urllib.request.urlopen(self.base_url + url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get_content_type(), "image/svg+xml")
                    self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(resp.headers["Cache-Control"], "no-store")
                    self.assertEqual(resp.headers["Content-Security-Policy"],
                                     "default-src 'none'; style-src 'unsafe-inline'; sandbox")
                    self.assertIn(b"<svg", resp.read())

    def test_pcb_svg_whitelist_and_cleanup(self):
        from pinbridge_eda.web import service

        payload = self._pcb_project(silk=False)
        _, response = self._post_json("/api/layout-check", payload)
        item, = response["items"]
        self.assertEqual((item["id"], item["severity"]), ("pcb_overview", "ok"))
        lc = response["layout_check"]
        url = lc["overview_url"]
        self.assertEqual(item["crop_image_url"], url)
        directory = service.resolve_pcb_svg_file(lc["session_token"], "pcb_overview.svg")[0].parent
        (directory / "crop_99_silk.svg").write_text("unlisted")

        def rejected(path, expected):
            with self.assertRaises(urllib.error.HTTPError) as error:
                self._get(path)
            with error.exception as exc:
                self.assertEqual(exc.code, expected)
                data = json.loads(exc.read())
                self.assertFalse(data["ok"])
                self.assertNotIn(str(directory), str(data))

        base = url.rsplit("/", 1)[0] + "/"
        for name in ("..", "%2e%2E%2f", "a\\b", "%5C", "%00", "%252e", "foo/bar"):
            rejected(base + name, 400)
        for name in ("data.txt", "crop_99_silk.svg"):
            rejected(base + name, 403)
        rejected("/api/pcb-svg/unknown/pcb_overview.svg", 404)
        for _ in range(8):
            last = service._run_pcb_layout_for_web(Path(payload["project_path"]))
        self.assertFalse(directory.exists())
        rejected(url, 404)
        last_dir = service.resolve_pcb_svg_file(last["session_token"], "pcb_overview.svg")[0].parent
        service.cleanup_pcb_view_sessions()
        self.assertFalse(last_dir.exists())
        rejected(last["overview_url"], 404)

    @patch("pinbridge_eda.web.service.find_lceda_cli", return_value=None)
    def test_model_vision_and_missing_pcb(self, _find_cli):
        from pinbridge_eda.llm_client import NON_MULTIMODAL_NOTICE_ZH, PROVIDER_PRESETS
        from pinbridge_eda.llm_client import MULTIMODAL_NOT_EXECUTED_NOTICE_ZH

        with_board = self._pcb_project()
        payload = {"project_path": str(ROOT / "examples/01_normal_stm32_board"), "kind": "pcb"}
        for preset, expected in [(None, "unknown"), ("deepseek", False), ("aliyun_qwen", True),
                                 ("custom", "unknown")]:
            model = PROVIDER_PRESETS.get(preset, {}).get("default_model", "custom-test")
            store = dict(active=None, configured=[])
            if preset:
                store = dict(active=dict(id="id1", model=model),
                             configured=[dict(id="id1", preset=preset, models=[model], default_model=model)])
            with self.subTest(preset=preset), patch("pinbridge_eda.web.service.load_models_store", return_value=store):
                for endpoint, key in (("/api/status", "active_model"), ("/api/models", "active")):
                    data = json.loads(self._get(endpoint)[2])
                    self.assertEqual(data["active_vision"]["supports_vision"], expected)
                    self.assertEqual(data["non_multimodal_notice_zh"], NON_MULTIMODAL_NOTICE_ZH)
                    self.assertEqual(data["multimodal_not_executed_notice_zh"], MULTIMODAL_NOT_EXECUTED_NOTICE_ZH)
                    if preset:
                        self.assertEqual(data[key]["supports_vision"], expected)
                        self.assertEqual(data[key]["notice_zh"], NON_MULTIMODAL_NOTICE_ZH)
                        self.assertEqual(data["configured"][0]["model_vision_map"][model], expected)
                for endpoint in ("/api/analyze", "/api/layout-check"):
                    lc = self._post_json(endpoint, payload)[1]["layout_check"]
                    self.assertFalse(lc["has_pcb"])
                    self.assertTrue(lc["pcb_skipped"])
                    self.assertIsNone(lc["overview_url"])
                    self.assertEqual(lc["visual_review"]["supports_vision"], expected)
                    self.assertEqual(lc["visual_review"]["notice_zh"], NON_MULTIMODAL_NOTICE_ZH)
                    for obj in (lc, lc["visual_review"]):
                        self.assertIs(obj["visual_review_executed"], False)
                        self.assertEqual(obj["visual_review_status"], "skipped")
                    checked = self._post_json(endpoint, with_board)[1]["layout_check"]
                    self.assertIs(checked["has_pcb"], True)
                    self.assertEqual(checked["visual_review"]["supports_vision"], expected)
                    self.assertEqual(checked["visual_review"]["multimodal_notice_zh"], MULTIMODAL_NOT_EXECUTED_NOTICE_ZH)
                    for obj in (checked, checked["visual_review"]):
                        self.assertIs(obj["visual_review_executed"], False)
                        self.assertEqual(obj["visual_review_status"], "not_executed")

    def test_pcb_banner_themes(self):
        css = self._get("/style.css")[2].decode()
        for prefix in ("", r'\[data-theme="dark"\]\s+'):
            self.assertRegex(css, r"(?m)^" + prefix + r"\.pcb-vision-banner\.info\s*\{"
                             r"(?=[^}]*background:)(?=[^}]*color:)(?=[^}]*border-color:)")

    def test_pcb_banner_states(self):
        import shutil
        import subprocess

        js = read_workbench(get=self._get)
        self.assertIn("var state = getPcbVisionBannerState(layoutCheck)", js)
        node = shutil.which("node")
        if not node:
            self.skipTest("Node unavailable")
        script = node_workbench(js, """
const assert = require('node:assert/strict');
globalThis.document = {createElement: () => ({
  setAttribute(k,v) { this[k] = v; }, removeAttribute(k) { delete this[k]; },
  get outerHTML() { return this.innerHTML; }
})};
const el = document.createElement();
const board = {has_pcb:true, visual_review:{model:'old', supports_vision:true}};
for (const capability of [true, false, 'unknown']) {
  S.modelsState = {active_vision:{model:'<test>', supports_vision:capability}};
  const tone = capability === true ? 'info' : 'warn';
  for (const executed of [false, undefined]) {
    const layout = {...board, visual_review_executed:executed};
    const state = getPcbVisionBannerState(layout);
    assert.equal(state.visible, true);
    assert.equal(state.tone, tone);
    assert.equal(state.title, (capability === true ? '当前模型支持看图（未执行 AI 实图复核）' :
      capability === false ? '当前模型不支持看图' : '未配置 / 视觉能力未知') + ' · <test>');
    assert.equal(renderVisionNoticeBanner(layout, el), renderVisionNoticeBanner(layout));
    assert.equal(el.className, 'pcb-vision-banner ' + tone);
    assert.equal(el['data-vision-state'], tone);
    assert.equal(el['data-visual-review-executed'], 'false');
    assert.ok(el.innerHTML.includes('&lt;test&gt;'));
    assert.ok(el.innerHTML.includes('未执行 AI 实图视觉复核'));
    assert.equal(el.innerHTML.includes('data-pcb-go-model="1"'), tone === 'warn');
    for (const extra of [{has_pcb:false}, {pcb_skipped:true}, {visual_review_executed:true}]) {
      assert.equal(renderVisionNoticeBanner({...layout,...extra}, el), '');
      assert.ok(el.className.includes('hidden'));
      assert.equal(el.innerHTML, '');
    }
  }
}
S.modelsState = {ok:true, active:null};
assert.equal(getPcbVisionBannerState(board).tone, 'warn');
""")
        subprocess.run([node, "-"], input=script, encoding="utf-8", check=True, timeout=10)

    def test_inline_icon_and_favicon_fallback(self) -> None:
        self.assertIn(b'rel="icon"', self._get("/")[2])
        with urllib.request.urlopen(f"{self.base_url}/favicon.ico", timeout=10) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(resp.headers["Content-Length"], "0")
            self.assertEqual(resp.headers["Cache-Control"], "no-store")
            self.assertEqual(resp.read(), b"")

    def test_static_assets_and_decoupling_hygiene(self) -> None:
        scripts = app_script_names(self._get("/")[2].decode("utf-8"))
        self.assertIn("app.js", scripts)
        for route, expected_mime in [
            ("/", "text/html"),
            ("/style.css", "text/css"),
            *(("/" + name, "application/javascript") for name in scripts),
        ]:
            status, ctype, raw = self._get(route)
            self.assertEqual(status, 200)
            self.assertIn(expected_mime, ctype)
            self.assertGreater(len(raw), 100)

        web_py_dir = SRC / "pinbridge_eda" / "web"
        for py_file in web_py_dir.glob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"<\s*(div|style|script|html|body)\b", content, re.IGNORECASE),
                f"{py_file.name} 不应包含 HTML/CSS/JS 标签拼接",
            )

        static_dir = web_py_dir / "static"
        index_html = (static_dir / "index.html").read_text(encoding="utf-8")
        app_js = read_workbench(static_dir)
        self.assertIn("FOOTPRINT_LCSC_MISMATCH", app_js)
        self.assertNotIn("uncfgList", index_html)
        self.assertNotIn('id="modelList"', index_html)
        self.assertNotIn("高级 AI 助手", index_html + app_js)
        self.assertIn("formActiveModel", index_html)
        self.assertIn("btnDiscoverModels", index_html)
        self.assertIn("discoverPanel", index_html)
        self.assertIn("discoverSearch", index_html)
        self.assertIn("btnClearDiscoverSearch", index_html)
        self.assertIn("btnToggleCustomModel", index_html)
        self.assertNotIn("exportFileSelect", index_html)
        self.assertIn("btnExportSingle", index_html)
        self.assertIn("btnExportSingleToggle", index_html)
        self.assertIn("exportSingleMenu", index_html)
        self.assertIn("exportSingleSummary", index_html)
        self.assertIn("exportSingleList", index_html)
        self.assertIn("btnLlmGenToggle", index_html)
        self.assertIn("btnLlmCancel", index_html)
        self.assertIn("btnAdvCancel", index_html)
        self.assertIn("btnPackSelectLlm", index_html)
        self.assertIn("llmGenMenu", index_html)
        self.assertIn("llmGenList", index_html)
        self.assertIn("btnLlmConfirmGen", index_html)
        self.assertIn("btnExportZip", index_html)
        self.assertIn("btnExportPackToggle", index_html)
        self.assertIn("exportPackMenu", index_html)
        self.assertIn("exportPackSummary", index_html)
        self.assertIn("exportPackList", index_html)
        self.assertIn("btnPackConfirmZip", index_html)
        self.assertIn("btnToggleCodeView", index_html)
        self.assertIn("llmDisclaimerBar", index_html)
        self.assertIn("使用模型生成后可切换（模型）版", app_js)
        self.assertIn("本机数据", app_js)
        self.assertIn("约 4–8 分钟", app_js)
        self.assertIn("约 2–4 分钟", app_js)
        self.assertNotIn('id="btnDl"', index_html)
        self.assertIn("展开模型列表", index_html + app_js)
        self.assertIn("收起模型列表", app_js)
        self.assertNotIn("展开推荐模型", index_html + app_js)
        self.assertNotIn(">推荐<", index_html + app_js)
        self.assertIn("agent-guide-card", index_html)
        self.assertIn("btnCopyAppDir", index_html)
        self.assertIn("btnOpenAppDir", index_html)
        self.assertIn('id="btnCopyMcp"', index_html)
        self.assertIn('data-role="copy-mcp-config"', index_html)
        self.assertIn('btnCopyMcp', app_js)
        self.assertIn("需接入大模型 · 结果仅供参考，通电与打样前请人工复核", index_html)
        self.assertIn("正在使用", index_html)
        self.assertIn("DeepSeek Harness (dsh)", index_html)
        self.assertIn("高级功能", app_js)
        self.assertIn("上电前安全核查", app_js)
        self.assertIn("外设驱动模板", app_js)
        self.assertIn("BOM 优化与替代建议", app_js)
        self.assertIn("当前工程未发现电路异常，无需定位或高亮故障器件。", app_js)
        self.assertNotIn("直接点击画布中的任意器件（如 U1）", app_js)

        external_ref_re = re.compile(
            r"""(?:src|href)\s*=\s*["']https?://|@import\s+url\(["']?https?://|fetch\(\s*["']https?://""",
            re.IGNORECASE,
        )
        for st_file in [static_dir / "index.html", static_dir / "style.css", *static_dir.glob("app*.js")]:
            text = st_file.read_text(encoding="utf-8")
            self.assertIsNone(external_ref_re.search(text), f"{st_file.name} 不应包含外部 HTTP/HTTPS CDN 或远程脚本引用")
            self.assertNotIn("sk-demo", text, f"{st_file.name} 不应包含假密钥 Mock 数据")
            self.assertNotIn("零幻觉", text, f"{st_file.name} 不应包含营销化措辞")
            self.assertNotIn("AI 增强", text, f"{st_file.name} 不应包含营销化措辞")
            self.assertNotIn("AI增强", text, f"{st_file.name} 不应包含营销化措辞")

        for py_file in web_py_dir.glob("*.py"):
            py_text = py_file.read_text(encoding="utf-8")
            self.assertNotIn("零幻觉", py_text, f"{py_file.name} 不应包含营销化措辞")
            self.assertNotIn("AI 增强", py_text, f"{py_file.name} 不应包含营销化措辞")

    def test_repo_wide_no_forbidden_marketing_terms(self) -> None:
        forbidden_terms = ("零幻觉", "0幻觉", "0 幻觉", "AI增强", "AI 增强")
        scan_exts = {".py", ".md", ".txt", ".html", ".js", ".css", ".bat", ".json"}
        targets: list[Path] = [
            ROOT / "README.md",
            ROOT / "AGENTS.md",
            ROOT / "start_workbench.bat",
        ]
        for sub_dir in ("skills", "setup_tools", "docs", "src", "examples", "benchmarks"):
            base = ROOT / sub_dir
            if not base.exists():
                continue
            for item in base.rglob("*"):
                if "__pycache__" in item.parts or ".git" in item.parts:
                    continue
                if item.is_file() and item.suffix.lower() in scan_exts:
                    targets.append(item)

        self.assertGreater(len(targets), 10)
        for fpath in targets:
            text = fpath.read_text(encoding="utf-8")
            rel = fpath.relative_to(ROOT).as_posix()
            for term in forbidden_terms:
                self.assertNotIn(term, text, f"{rel} 不应包含违禁营销措辞: {term}")

        readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("官方公开仓库", readme_text)
        self.assertIn("非嘉立创", readme_text)

        for crlf_path in (ROOT / "start_workbench.bat", ROOT / "setup_tools" / "查看环境与依赖说明.txt"):
            raw = crlf_path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{crlf_path.name} 不应含 UTF-8 BOM")
            self.assertEqual(raw.count(b"\n") - raw.count(b"\r\n"), 0, f"{crlf_path.name} 应统一使用 CRLF")
            self.assertGreater(raw.count(b"\r\n"), 0)

    def test_status_and_analyze_normal_orphan_and_oversized_guard(self) -> None:
        status, _, raw = self._get("/api/status")
        self.assertEqual(status, 200)
        status_json = json.loads(raw.decode("utf-8"))
        self.assertTrue(status_json["ok"])
        self.assertTrue(status_json["service_ready"])
        self.assertIn("c_compiler_available", status_json)
        self.assertIn("lceda_available", status_json)
        self.assertIn("llm_configured", status_json)
        expected_app_dir = service._repo_root().resolve()
        package = Path(pinbridge_eda.__file__).resolve().parent
        self.assertEqual(expected_app_dir, ROOT.resolve() if package == (SRC / "pinbridge_eda").resolve() else package)
        self.assertEqual(status_json["app_dir"], str(expected_app_dir))
        if (expected_app_dir / "examples").is_dir():
            by_key = {item["key"]: item for item in status_json["examples"]}
            self.assertIn("01_normal_stm32_board", by_key)
            self.assertTrue(any("示例1" in item["name"] for item in status_json["examples"]))
            self.assertFalse(by_key["01_normal_stm32_board"]["diff_only"])
            self.assertFalse(by_key["02_faulty_diagnostics_board"]["diff_only"])
            self.assertTrue(by_key["03_revision_v1"]["diff_only"])
            self.assertTrue(by_key["03_revision_v2"]["diff_only"])
        else:
            self.assertEqual(status_json["examples"], [])

        # 正常工程分析：真实坐标 + pcb_skipped + smt_summary
        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        code, res = self._post_json("/api/analyze", {"project_path": str(normal_dir)})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        analysis = res["analysis"]
        self.assertTrue(analysis["pcb_skipped"])
        self.assertEqual(res["diagnostics_cards"], [])
        self.assertEqual(len(analysis["layout_preview"]["components"]), 21)
        self.assertIn("pin_bounds", analysis["layout_preview"]["components"][0])
        self.assertGreater(len(analysis["layout_preview"]["net_links"]), 0)
        self.assertIn("x", analysis["layout_preview"]["components"][0])
        self.assertIn("y", analysis["layout_preview"]["components"][0])
        self.assertIn("total_count", res["smt_summary"])
        self.assertIn("basic_count", res["smt_summary"])

        # 连续分析 3 个不同样例后，recent_projects 最多保留最近 2 条
        faulty_dir = ROOT / "examples" / "02_faulty_diagnostics_board"
        v1_dir = ROOT / "examples" / "03_revision_v1_v2" / "v1"
        self._post_json("/api/analyze", {"project_path": str(faulty_dir)})
        _, third_res = self._post_json("/api/analyze", {"project_path": str(v1_dir)})
        self.assertEqual(len(third_res["recent_projects"]), 2)

        # 孤立 .eprj3 索引文件分析
        orphan_dir = Path(self._tmp.name) / "lonely_index"
        orphan_dir.mkdir(parents=True, exist_ok=True)
        (orphan_dir / "lonely.eprj3").write_text('["DOCTYPE","PROJECT","1.0"]', encoding="utf-8")
        code, orphan_res = self._post_json("/api/analyze", {"project_path": str(orphan_dir)})
        self.assertEqual(code, 200)
        self.assertTrue(orphan_res["analysis"]["project_health"]["is_orphan_index"])
        self.assertGreater(len(orphan_res["analysis"]["file_checklist"]), 0)

        # 超过 2000 个文件的目录防呆拦截
        huge_dir = Path(self._tmp.name) / "huge_dir"
        huge_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(2005):
            (huge_dir / f"f_{idx}.txt").write_bytes(b"1")
        code, err_res = self._post_json("/api/analyze", {"project_path": str(huge_dir)})
        self.assertEqual(code, 400)
        self.assertFalse(err_res["ok"])
        self.assertIn("2000", err_res["error"])

    def test_generate_diff_highlight_and_layout_check(self) -> None:
        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        faulty_dir = ROOT / "examples" / "02_faulty_diagnostics_board"
        v1_dir = ROOT / "examples" / "03_revision_v1_v2" / "v1"
        v2_dir = ROOT / "examples" / "03_revision_v1_v2" / "v2"

        # 生成固件与校验轨迹
        code, gen_res = self._post_json("/api/generate", {"project_path": str(normal_dir)})
        self.assertEqual(code, 200)
        self.assertTrue(gen_res["ok"])
        self.assertFalse(gen_res["blocked"])
        self.assertTrue(gen_res["pcb_skipped"])
        self.assertIn("board_pins_h", gen_res["artifacts"])
        self.assertIn("bringup_test_c", gen_res["artifacts"])
        self.assertGreater(len(gen_res["artifacts"]["verify_trace"]), 0)

        # 改版对比
        code, diff_res = self._post_json(
            "/api/diff",
            {"v1_path": str(v1_dir), "v2_path": str(v2_dir)},
        )
        self.assertEqual(code, 200)
        self.assertTrue(diff_res["ok"])
        self.assertIn("kpi_counts", diff_res)
        self.assertEqual([w.get("code") for w in diff_res.get("warnings") or []], ["FOOTPRINT_LCSC_MISMATCH"])

        v2_preview = diff_res.get("v2_layout_preview") or {}
        comp_by_des = {c["designator"]: c for c in v2_preview.get("components") or []}
        self.assertEqual(set(comp_by_des.keys()), {"U1", "LED1", "J1", "R_PU"})
        for des, comp_item in comp_by_des.items():
            self.assertIn("pin_bounds", comp_item, f"{des} 应包含真实引脚包围盒 pin_bounds")
        wires_by_net = {w["net"]: w for w in v2_preview.get("wires") or []}
        self.assertEqual({wires_by_net["LED_STATUS"].get("from_part"), wires_by_net["LED_STATUS"].get("to_part")}, {"U1", "LED1"})
        self.assertEqual({wires_by_net["I2C1_SCL"].get("from_part"), wires_by_net["I2C1_SCL"].get("to_part")}, {"U1", "R_PU"})
        self.assertEqual({wires_by_net["UART1_TX"].get("from_part"), wires_by_net["UART1_TX"].get("to_part")}, {"U1", "J1"})
        self.assertEqual({wires_by_net["UART1_RX"].get("from_part"), wires_by_net["UART1_RX"].get("to_part")}, {"U1", "J1"})
        net_links_by_net = {lk["net"]: lk for lk in v2_preview.get("net_links") or []}
        self.assertIn("VCC_3V3", net_links_by_net)
        self.assertIn("GND", net_links_by_net)
        self.assertTrue(net_links_by_net["VCC_3V3"]["is_power"])
        self.assertEqual({net_links_by_net["VCC_3V3"]["from_part"], net_links_by_net["VCC_3V3"]["to_part"]}, {"U1", "J1"})
        self.assertTrue(net_links_by_net["GND"]["is_power"])
        self.assertEqual({net_links_by_net["GND"]["from_part"], net_links_by_net["GND"]["to_part"]}, {"U1", "J1"})
        self.assertNotIn("LED_STATUS", net_links_by_net)

        # 离线高亮（Mock list_sessions 返回空列表且不自动启动外部客户端）
        with (
            patch("pinbridge_eda.web.service.list_sessions", return_value=[]),
            patch("pinbridge_eda.web.service.open_project", side_effect=OSError("no gui session")),
        ):
            code, hl_res = self._post_json(
                "/api/highlight",
                {"components": ["U1"], "project_path": str(normal_dir)},
            )
        self.assertEqual(code, 200)
        self.assertFalse(hl_res["ok"])
        self.assertTrue(hl_res["offline"])

        # 图面体检：原理图扫描 + 缺 PCB 标记 pcb_skipped=True + 局部真实坐标数据包（不含内部开发排期文案）
        code, sch_layout = self._post_json(
            "/api/layout-check",
            {"project_path": str(faulty_dir), "kind": "sch"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(sch_layout["ok"])
        self.assertGreater(len(sch_layout["items"]), 0)
        first_item = sch_layout["items"][0]
        self.assertIn("crop_image_url", first_item)
        self.assertIn("crop_svg", first_item)
        self.assertIn("crop_region", first_item)
        self.assertIn("target_type", first_item)
        self.assertNotIn("第 3 周", json.dumps(sch_layout, ensure_ascii=False))

        # 诊断卡片 title 与 why 不得完全复读
        _, faulty_ana = self._post_json("/api/analyze", {"project_path": str(faulty_dir)})
        self.assertGreater(len(faulty_ana["diagnostics_cards"]), 0)
        for card in faulty_ana["diagnostics_cards"]:
            self.assertNotEqual(card["title"], card["why"], "诊断卡片标题与原因解释不应完全重复")

        code, pcb_layout = self._post_json(
            "/api/layout-check",
            {"project_path": str(normal_dir), "kind": "pcb"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(pcb_layout["pcb_skipped"])

    def test_models_empty_and_subscription_mismatch_guard(self) -> None:
        status, _, raw = self._get("/api/models")
        self.assertEqual(status, 200)
        models_state = json.loads(raw.decode("utf-8"))
        self.assertEqual(models_state["configured"], [])
        self.assertIsNone(models_state["active"])

        # sk-sp- 错配按量端点 -> 400 阻断
        code, bad_res = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "aliyun_qwen",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "api_key": "sk-sp-test1234567890",
            },
        )
        self.assertEqual(code, 400)
        self.assertFalse(bad_res["ok"])
        self.assertTrue(bad_res["blocked_by_mismatch"])

        # 改用百炼 Coding Plan 专属端点 -> 保存成功并脱敏返回
        code, ok_res = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "aliyun_qwen",
                "base_url": "https://coding.dashscope.aliyuncs.com/v1",
                "api_key": "sk-sp-test1234567890",
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(ok_res["ok"])
        self.assertEqual(len(ok_res["configured"]), 1)

        _, _, after_raw = self._get("/api/models")
        after_json = json.loads(after_raw.decode("utf-8"))
        saved = after_json["configured"][0]
        self.assertTrue(saved["has_key"])
        self.assertTrue(saved["is_subscription"])
        self.assertIn("••••••••", saved["key_masked"])
        self.assertNotIn("sk-sp-test1234567890", json.dumps(after_json))

        # action="test" 验证已配置模型连通探测
        with patch(
            "pinbridge_eda.web.service.make_openai_client",
            return_value=lambda _msgs: {"content": "OK", "model": "qwen3-coder-plus", "latency_ms": 128},
        ):
            t_code, t_res = self._post_json("/api/models", {"action": "test", "id": saved["id"]})
        self.assertEqual(t_code, 200)
        self.assertTrue(t_res["ok"])
        self.assertEqual(t_res["latency_ms"], 128)
        self.assertEqual(t_res["reply_preview"], "OK")

    def test_models_app_dir_and_open_app_dir_endpoint(self) -> None:
        status, _, raw = self._get("/api/models")
        self.assertEqual(status, 200)
        models_json = json.loads(raw.decode("utf-8"))
        expected_app_dir = service._repo_root().resolve()
        self.assertEqual(models_json["app_dir"], str(expected_app_dir))

        # Mock 系统打开文件夹与置顶调用，确保测试不会真的弹出桌面资源管理器窗口
        with (
            patch("pinbridge_eda.web.service.subprocess.Popen") as mock_popen,
            patch("pinbridge_eda.web.service._bring_explorer_window_to_front", return_value=True) as mock_focus,
        ):
            code, res = self._post_json("/api/open-app-dir", {})
            self.assertEqual(code, 200)
            self.assertTrue(res["ok"])
            self.assertEqual(res["path"], str(expected_app_dir))
            self.assertEqual(res["parent_dir"], str(expected_app_dir.parent))
            self.assertEqual(mock_popen.call_count, 1)
            if sys.platform == "win32":
                self.assertTrue(res["focused"])
                mock_popen.assert_called_once_with(["explorer.exe", f"/select,{expected_app_dir}"])
                mock_focus.assert_called_once_with(expected_app_dir.parent.name)

    def test_status_default_static_no_subprocess_and_explicit_probe_cache(self) -> None:
        with (
            patch("pinbridge_eda.web.service.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe")),
            patch("pinbridge_eda.web.service.run_cli_command", return_value={"ok": True, "stdout_preview": ["lceda-pro V4.1.128"]}) as mock_cli,
            patch("pinbridge_eda.web.service.list_sessions", return_value=[]) as mock_sessions,
            patch("pinbridge_eda.cli_probe.subprocess.Popen") as mock_popen,
            patch("pinbridge_eda.cli_probe.subprocess.run") as mock_run,
        ):
            status, _, raw = self._get("/api/status")
            self.assertEqual(status, 200)
            st_json = json.loads(raw.decode("utf-8"))
            self.assertTrue(st_json["ok"])
            self.assertTrue(st_json["offline_ready"])
            self.assertTrue(st_json["eda"]["cli_found"])
            self.assertFalse(st_json["eda"]["probed"])
            self.assertEqual(mock_cli.call_count, 0)
            self.assertEqual(mock_sessions.call_count, 0)
            self.assertEqual(mock_popen.call_count, 0)
            self.assertEqual(mock_run.call_count, 0)

            status1, _, raw1 = self._get("/api/status?probe=1")
            self.assertEqual(status1, 200)
            st1 = json.loads(raw1.decode("utf-8"))
            self.assertTrue(st1["eda"]["probed"])
            self.assertEqual(mock_cli.call_count, 1)
            self.assertEqual(mock_sessions.call_count, 1)

            status2, _, raw2 = self._get("/api/status?probe=1")
            self.assertEqual(status2, 200)
            st2 = json.loads(raw2.decode("utf-8"))
            self.assertTrue(st2["eda"]["probed"])
            self.assertEqual(mock_cli.call_count, 1)
            self.assertEqual(mock_sessions.call_count, 1)

    def test_home_only_session_status_and_auto_open_highlight(self) -> None:
        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        home_session = [{"sessionId": "home-only-1", "status": "alive", "path": None}]

        with (
            patch("pinbridge_eda.web.service.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe")),
            patch("pinbridge_eda.web.service.run_cli_command", return_value={"ok": True, "stdout_preview": ["lceda-pro V4.1.126"]}) as mock_cli,
            patch("pinbridge_eda.web.service.list_sessions", return_value=home_session) as mock_sessions,
        ):
            status, _, raw = self._get("/api/status")
            self.assertEqual(status, 200)
            st_json = json.loads(raw.decode("utf-8"))
            self.assertTrue(st_json["lceda_available"])
            self.assertTrue(st_json["eda"]["cli_found"])
            self.assertFalse(st_json["eda"]["probed"])
            mock_cli.assert_not_called()
            mock_sessions.assert_not_called()

            status, _, raw = self._get("/api/status?probe=1")
            self.assertEqual(status, 200)
            st_json = json.loads(raw.decode("utf-8"))
            self.assertTrue(st_json["eda"]["home_only"])
            self.assertFalse(st_json["eda"]["connected"])
            self.assertIsNone(st_json["eda"]["active_session_id"])
            self.assertTrue(st_json["eda"]["probed"])

        # 轻量离线样例：仅主页面时不误调 open_project，秒级降级提示
        with (
            patch("pinbridge_eda.web.service.list_sessions", return_value=home_session),
            patch("pinbridge_eda.web.service.open_project") as mock_open_lite,
        ):
            code, lite_res = self._post_json(
                "/api/highlight",
                {"components": ["U1"], "project_path": str(normal_dir)},
            )
            self.assertEqual(code, 200)
            self.assertFalse(lite_res["ok"])
            self.assertTrue(lite_res["offline"])
            self.assertIn("轻量离线样例", lite_res["message"])
            mock_open_lite.assert_not_called()

        # 含完整 profile.sheets 的真实工程：自动跳过空主页面、拉起工程并置前高亮
        real_dir = Path(self._tmp.name) / "FullBoard"
        real_dir.mkdir(parents=True, exist_ok=True)
        real_eprj = (real_dir / "FullBoard.eprj3").resolve()
        real_eprj.write_text(
            json.dumps({"name": "FullBoard", "format": "folder", "profile": {"sheets": {"s1": {"title": "P1"}}}}),
            encoding="utf-8",
        )
        with (
            patch("pinbridge_eda.web.service.list_sessions", return_value=home_session),
            patch("pinbridge_eda.web.service.open_project", return_value={"sessionId": "opened-proj-2"}) as mock_open,
            patch("pinbridge_eda.web.service.ensure_schematic_open", return_value={"opened": True, "docReady": True}) as mock_open_sch,
            patch("pinbridge_eda.web.service.highlight_targets", return_value={"crossProbed": True, "selected": True, "zoomed": True}) as mock_hl,
            patch("pinbridge_eda.web.service.bring_lceda_window_to_front", return_value=True) as mock_focus,
        ):
            code, hl_res = self._post_json(
                "/api/highlight",
                {"components": ["U1"], "project_path": str(real_dir)},
            )
            self.assertEqual(code, 200)
            self.assertTrue(hl_res["ok"])
            self.assertFalse(hl_res["offline"])
            self.assertTrue(hl_res["auto_opened"])
            self.assertTrue(hl_res["focused"])
            self.assertEqual(hl_res["session_id"], "opened-proj-2")
            mock_open.assert_called_once_with(real_eprj, headless=False)
            mock_open_sch.assert_called_once_with("opened-proj-2")
            mock_hl.assert_called_once_with("opened-proj-2", components=["U1"], pins=None, nets=None, zoom=True)
            mock_focus.assert_called_once_with("FullBoard")

    def test_clean_machine_fallback_and_advanced_feature_api(self) -> None:
        normal_dir = ROOT / "examples" / "01_normal_stm32_board"

        # 1. 模拟纯净电脑：无嘉立创客户端、无 C 编译器、未配置模型，仍可正常启动并跑通核心样例
        with (
            patch("pinbridge_eda.web.service.find_lceda_cli", return_value=None),
            patch("pinbridge_eda.web.service._detect_c_compiler", return_value=None),
        ):
            status, _, raw = self._get("/api/status")
            self.assertEqual(status, 200)
            st_json = json.loads(raw.decode("utf-8"))
            self.assertFalse(st_json["c_compiler_available"])
            self.assertFalse(st_json["lceda_available"])
            self.assertFalse(st_json["llm_configured"])

        # 未配置模型时调高级功能：返回干净的 model_required=True 引导，不报 HTTP 500
        code, no_model_res = self._post_json(
            "/api/advanced-feature",
            {"project_path": str(normal_dir), "feature_id": "power_safety"},
        )
        self.assertEqual(code, 200)
        self.assertFalse(no_model_res["ok"])
        self.assertTrue(no_model_res["model_required"])

        # 2. 保存模拟模型后调用高级功能：Prompt 必须基于真实网表，外设驱动模板严格带入 board_pins.h
        save_code, _ = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "deepseek",
                "api_key": "sk-normal-mock-key-1234",
            },
        )
        self.assertEqual(save_code, 200)

        captured_prompts = []

        def _fake_client(messages):
            captured_prompts.append(messages)
            user_txt = messages[-1]["content"]
            if "board_pins.h" in user_txt:
                return {
                    "content": '```c\n#include "board_pins.h"\nvoid demo_init(void) {}\n```',
                    "model": "deepseek-chat",
                    "latency_ms": 25,
                }
            return {
                "content": "> 结果仅供参考，通电与打样前请人工复核。\n\n## 核查清单\n- 确认 VCC_3V3 对地阻值",
                "model": "deepseek-chat",
                "latency_ms": 20,
            }

        with patch("pinbridge_eda.web.service.make_openai_client", return_value=_fake_client):
            for fid, expected_file in [
                ("power_safety", "power_safety_checklist.md"),
                ("peripheral_driver", "peripheral_drivers_template.c"),
                ("bom_optimize", "bom_optimization.md"),
            ]:
                f_code, f_res = self._post_json(
                    "/api/advanced-feature",
                    {"project_path": str(normal_dir), "feature_id": fid},
                )
                self.assertEqual(f_code, 200, f_res)
                self.assertTrue(f_res["ok"])
                self.assertEqual(f_res["filename"], expected_file)
                self.assertIn("仅供参考", f_res["disclaimer"])
                if fid == "peripheral_driver":
                    self.assertIn('#include "board_pins.h"', f_res["content"])
                    self.assertNotIn("```", f_res["content"])
                    self.assertIn("@pinbridge", captured_prompts[-1][-1]["content"])

    def test_discover_models_remote_dedupe_and_no_key_leak(self) -> None:
        secret = "sk-discover-secret-token-9988"

        class _FakeResp:
            def __init__(self, body: dict) -> None:
                self._raw = json.dumps(body).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        captured_headers: dict[str, str] = {}
        captured_urls: list[str] = []

        def _fake_urlopen(req, timeout=12):
            captured_urls.append(req.full_url)
            captured_headers.update({k.lower(): v for k, v in req.header_items()})
            return _FakeResp(
                {
                    "data": [
                        {"id": "qwen-max"},
                        {"id": "zeta-custom"},
                        {"id": "qwen-max"},
                        {"id": "alpha-model"},
                        {"id": "qwen-plus"},
                        {"id": ""},
                    ]
                }
            )

        with patch("pinbridge_eda.llm_client._open_url", side_effect=_fake_urlopen):
            code, res = self._post_json(
                "/api/models/discover",
                {
                    "kind": "preset",
                    "preset": "aliyun_qwen",
                    "api_key": secret,
                },
            )

        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        self.assertFalse(res["fallback"])
        self.assertEqual(res["source"], "remote")
        self.assertEqual(captured_urls[0], "https://dashscope.aliyuncs.com/compatible-mode/v1/models")
        self.assertEqual(captured_headers.get("authorization"), f"Bearer {secret}")
        # 去重并按纯不区分大小写字母序排序（不强行按推荐列表置顶）
        self.assertEqual(
            res["models"],
            ["alpha-model", "qwen-max", "qwen-plus", "zeta-custom"],
        )
        self.assertNotIn("recommended_models", res)
        self.assertNotIn(secret, json.dumps(res, ensure_ascii=False))

    def test_discover_models_reuses_saved_key_without_leak(self) -> None:
        saved_secret = "sk-saved-real-secret-7766"
        save_code, save_res = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "deepseek",
                "api_key": saved_secret,
            },
        )
        self.assertEqual(save_code, 200)
        saved_id = save_res["configured"][0]["id"]

        class _FakeResp:
            def read(self) -> bytes:
                return json.dumps({"data": [{"id": "deepseek-reasoner"}, {"id": "deepseek-chat"}]}).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        seen_auths: list[str] = []

        def _fake_urlopen(req, timeout=12):
            headers = {k.lower(): v for k, v in req.header_items()}
            seen_auths.append(headers.get("authorization", ""))
            return _FakeResp()

        with patch("pinbridge_eda.llm_client._open_url", side_effect=_fake_urlopen):
            # 1) 留空 api_key 时复用已保存密钥
            c1, r1 = self._post_json("/api/models/discover", {"id": saved_id, "kind": "preset", "preset": "deepseek", "api_key": ""})
            # 2) 传入脱敏掩码时同样复用已保存密钥
            c2, r2 = self._post_json("/api/models/discover", {"id": saved_id, "kind": "preset", "preset": "deepseek", "api_key": "sk-sav••••7766"})

        self.assertEqual(c1, 200)
        self.assertEqual(c2, 200)
        self.assertEqual(seen_auths, [f"Bearer {saved_secret}", f"Bearer {saved_secret}"])
        self.assertEqual(r1["models"], ["deepseek-chat", "deepseek-reasoner"])
        self.assertNotIn(saved_secret, json.dumps(r1, ensure_ascii=False))
        self.assertNotIn(saved_secret, json.dumps(r2, ensure_ascii=False))

    def test_discover_models_graceful_fallback_on_unsupported_endpoint(self) -> None:
        secret = "sk-fallback-secret-1122"
        http_404 = urllib.error.HTTPError(
            url="https://api.anthropic.com/v1/models",
            code=404,
            msg="Not Found",
            hdrs=None,
            fp=None,
        )
        try:
            with patch("pinbridge_eda.llm_client._open_url", side_effect=http_404):
                code, res = self._post_json(
                    "/api/models/discover",
                    {
                        "kind": "preset",
                        "preset": "anthropic_claude",
                        "api_key": secret,
                    },
                )
        finally:
            http_404.close()
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        self.assertTrue(res["fallback"])
        self.assertEqual(res["source"], "fallback")
        self.assertEqual(res["models"], [])
        self.assertEqual(res["message"], "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。")
        self.assertNotIn(secret, json.dumps(res, ensure_ascii=False))

        # 网络异常时同样温和降级提示改用手动添加，并屏蔽异常文本中可能携带的密钥
        net_err = urllib.error.URLError(f"Bearer {secret} connection refused")
        with patch("pinbridge_eda.llm_client._open_url", side_effect=net_err):
            c2, r2 = self._post_json(
                "/api/models/discover",
                {
                    "kind": "preset",
                    "preset": "deepseek",
                    "api_key": secret,
                },
            )
        self.assertEqual(c2, 200)
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["fallback"])
        self.assertEqual(r2["models"], [])
        self.assertEqual(r2["message"], "当前接口不支持自动拉取模型列表，请使用下方手动添加模型 ID。")
        self.assertNotIn(secret, json.dumps(r2, ensure_ascii=False))

        # sk-sp- 错配按量地址时拦截且不发网络请求
        with patch("pinbridge_eda.llm_client._open_url") as mock_open:
            c3, r3 = self._post_json(
                "/api/models/discover",
                {
                    "kind": "preset",
                    "preset": "aliyun_qwen",
                    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    "api_key": "sk-sp-bad-discover-key",
                },
            )
        self.assertEqual(c3, 400)
        self.assertFalse(r3["ok"])
        self.assertTrue(r3["blocked_by_mismatch"])
        mock_open.assert_not_called()

    def test_models_save_and_switch_deduplicates_and_persists_selection(self) -> None:
        from pinbridge_eda.web.storage import get_data_dir

        # 先验证保存含重复 qwen-max 且指定 selected_model="qwen-plus"
        code, res = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "aliyun_qwen",
                "api_key": "sk-test-dedupe-001",
                "models": ["qwen-max", "qwen-max", "qwen-plus", "  ", "qwen-turbo", "qwen-plus"],
                "selected_model": "qwen-plus",
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        saved = res["configured"][0]
        self.assertEqual(saved["models"], ["qwen-max", "qwen-plus", "qwen-turbo"])
        self.assertEqual(saved["default_model"], "qwen-plus")
        self.assertEqual(res["active"]["model"], "qwen-plus")

        # 切换到 qwen-turbo 并验证持久化
        sw_code, sw_res = self._post_json(
            "/api/models",
            {"action": "set_active", "id": saved["id"], "model": "qwen-turbo"},
        )
        self.assertEqual(sw_code, 200)
        self.assertEqual(sw_res["active"]["model"], "qwen-turbo")
        self.assertEqual(sw_res["configured"][0]["default_model"], "qwen-turbo")

        # 若磁盘遗留历史重复条目，GET /api/models 读取时也会自动去重
        store_file = get_data_dir() / "web_models.json"
        raw_store = json.loads(store_file.read_text(encoding="utf-8"))
        raw_store["configured"][0]["models"] = ["qwen-max", "qwen-max", "qwen-turbo"]
        store_file.write_text(json.dumps(raw_store, ensure_ascii=False), encoding="utf-8")

        st, _, raw = self._get("/api/models")
        self.assertEqual(st, 200)
        refreshed = json.loads(raw.decode("utf-8"))
        self.assertEqual(refreshed["configured"][0]["models"], ["qwen-max", "qwen-turbo"])

    def test_generate_with_llm_returns_complete_artifacts_and_duration(self) -> None:
        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        save_code, _ = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "deepseek",
                "api_key": "sk-llm-gen-mock-9900",
                "models": ["deepseek-chat"],
                "selected_model": "deepseek-chat",
            },
        )
        self.assertEqual(save_code, 200)

        from pinbridge_eda.firmware_gen import render_board_pins_h, render_bringup_test_c
        from pinbridge_eda.topology_engine import analyze_project

        analysis = analyze_project(normal_dir)
        expected_header = render_board_pins_h(analysis)
        expected_source = render_bringup_test_c(analysis)

        def _fake_llm_client(messages):
            sys_txt = messages[0]["content"]
            user_txt = messages[-1]["content"]
            if "bringup_test.c" in sys_txt:
                return {
                    "content": "```c\n/* LLM-SOURCE-MARKER */\n" + expected_source + "\n```",
                    "model": "deepseek-chat",
                    "latency_ms": 55,
                }
            if "report.md" in user_txt or "工程诊断与上电核查报告" in sys_txt:
                return {
                    "content": "```markdown\n# LLM-REPORT-MARKER\n\n> 大模型辅助生成 · 仅供参考\n\n- 模型：deepseek-chat\n```",
                    "model": "deepseek-chat",
                    "latency_ms": 38,
                }
            return {
                "content": "```c\n/* LLM-HEADER-MARKER */\n" + expected_header + "\n```",
                "model": "deepseek-chat",
                "latency_ms": 42,
            }

        with patch("pinbridge_eda.web.service.make_openai_client", return_value=_fake_llm_client):
            code, res = self._post_json(
                "/api/generate",
                {"project_path": str(normal_dir), "use_llm": True},
            )

        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        self.assertIsInstance(res.get("duration_sec"), (int, float))
        self.assertEqual(res["active_model"]["model"], "deepseek-chat")
        self.assertTrue(res["llm"]["used"])
        self.assertTrue(res["llm"]["full_suite"])
        self.assertTrue(res["llm"]["header_ok"])
        self.assertTrue(res["llm"]["source_ok"])
        self.assertTrue(res["llm"]["report_ok"])
        self.assertTrue(res["llm"]["ok"])

        art = res["artifacts"]
        self.assertIn("LLM-HEADER-MARKER", art["board_pins_h"])
        self.assertIn("LLM-SOURCE-MARKER", art["bringup_test_c"])
        self.assertIn("LLM-REPORT-MARKER", art["report_md"])
        self.assertIn("C Code #1", art["verify_trace_raw"])
        self.assertIn("Report #1", art["verify_trace_raw"])
        self.assertIn("模型：deepseek-chat", art["verify_trace_raw"])
        self.assertIn("总耗时", art["verify_trace_raw"])
        self.assertIn("0.04s", art["verify_trace_raw"])
        self.assertNotIn("零幻觉", art["verify_trace_raw"])
        self.assertNotIn("零幻觉", art["report_md"])

        from pinbridge_eda.firmware_gen import prepend_llm_source_banner

        dup_c = prepend_llm_source_banner(
            "/* 生成来源：大模型辅助生成 · 仅供参考，通电与打样前请人工复核 */\n#include \"board_pins.h\"\n",
            "qwen4-max",
            is_markdown=False,
        )
        self.assertEqual(dup_c.count("生成来源"), 1)
        self.assertIn("模型：qwen4-max", dup_c)
        dup_md = prepend_llm_source_banner(
            "> **生成来源**：大模型辅助生成 · 仅供参考。\n\n# 标题\n",
            "kimi-k3.1-pro",
            is_markdown=True,
        )
        self.assertEqual(dup_md.count("生成来源"), 1)
        self.assertIn("模型：`kimi-k3.1-pro`", dup_md)

    def test_advanced_features_return_content_list_blocks_and_reject_empty(self) -> None:
        from pinbridge_eda.llm_client import chat_completion

        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        save_code, _ = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "deepseek",
                "api_key": "sk-adv-test-key-3344",
                "models": ["deepseek-chat"],
                "selected_model": "deepseek-chat",
            },
        )
        self.assertEqual(save_code, 200)

        # 1) 验证 OpenAI 兼容端点返回 list 分段 content block 时能正确拼接提取
        class _BlockResp:
            def read(self) -> bytes:
                return json.dumps(
                    {
                        "model": "deepseek-chat",
                        "choices": [
                            {
                                "message": {
                                    "content": [
                                        {"type": "text", "text": "第一段"},
                                        {"type": "reasoning", "text": "不应拼入"},
                                        {"type": "text", "text": "第二段"},
                                    ]
                                }
                            }
                        ],
                    }
                ).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        class _FakeOpener:
            def open(self, _req, timeout=120):
                return _BlockResp()

        with patch("pinbridge_eda.llm_client.urllib.request.build_opener", return_value=_FakeOpener()):
            cc_res = chat_completion(
                "https://api.deepseek.com/v1",
                "sk-adv-test-key-3344",
                "deepseek-chat",
                [{"role": "user", "content": "hi"}],
            )
        self.assertEqual(cc_res["content"], "第一段第二段")

        # 2) 实测 3 项高级功能均能返回完整非空正文与耗时
        def _fake_adv_client(messages):
            user_txt = messages[-1]["content"]
            if "board_pins.h" in user_txt:
                return {
                    "content": '```c\n#include "board_pins.h"\nvoid adv_driver_init(void) {}\n```',
                    "model": "deepseek-chat",
                    "latency_ms": 35,
                }
            return {
                "content": "> 结果仅供参考，通电与打样前请人工复核。\n\n## 高级分析结果\n- 检查 VCC_3V3",
                "model": "deepseek-chat",
                "latency_ms": 28,
            }

        with patch("pinbridge_eda.web.service.make_openai_client", return_value=_fake_adv_client):
            for fid in ("power_safety", "peripheral_driver", "bom_optimize"):
                c, r = self._post_json(
                    "/api/advanced-feature",
                    {"project_path": str(normal_dir), "feature_id": fid},
                )
                self.assertEqual(c, 200, r)
                self.assertTrue(r["ok"])
                self.assertTrue(r["content"].strip())
                self.assertIsInstance(r.get("duration_sec"), (int, float))
                self.assertIn("仅供参考", r["disclaimer"])

        # 3) 当模型返回空正文时，拒绝假成功并明确返回 HTTP 422
        with patch(
            "pinbridge_eda.web.service.make_openai_client",
            return_value=lambda _msgs: {"content": "   ", "model": "deepseek-chat", "latency_ms": 10},
        ):
            empty_code, empty_res = self._post_json(
                "/api/advanced-feature",
                {"project_path": str(normal_dir), "feature_id": "power_safety"},
            )
        self.assertEqual(empty_code, 422)
        self.assertFalse(empty_res["ok"])
        self.assertIn("模型返回内容为空", empty_res["error"])

    def test_export_zip_packages_exact_files_and_sanitizes_names(self) -> None:
        status, headers, raw_zip = self._post_raw(
            "/api/export-zip",
            {
                "board_name": "01_normal_stm32_board",
                "view_label": "deepseek-chat",
                "files": [
                    {"filename": "board_pins.h", "content": "#define PIN_TEST 1\n"},
                    {"filename": "../escape/report.md", "content": "# Report\n"},
                    {"filename": "board_pins.h", "content": "#duplicate should ignore\n"},
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "application/zip")
        disp = headers.get("content-disposition", "")
        self.assertIn("01_normal_stm32_board_deepseek-chat.zip", disp)

        with zipfile.ZipFile(io.BytesIO(raw_zip), mode="r") as zf:
            names = sorted(zf.namelist())
            self.assertEqual(names, ["board_pins.h", "report.md"])
            self.assertEqual(zf.read("board_pins.h").decode("utf-8"), "#define PIN_TEST 1\n")
            self.assertEqual(zf.read("report.md").decode("utf-8"), "# Report\n")

    def test_generate_with_llm_partial_targets_skips_unselected_items(self) -> None:
        from pinbridge_eda.firmware_gen import render_board_pins_h
        from pinbridge_eda.topology_engine import analyze_project

        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        save_code, _ = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "deepseek",
                "api_key": "sk-partial-test-1122",
                "models": ["deepseek-chat"],
                "selected_model": "deepseek-chat",
            },
        )
        self.assertEqual(save_code, 200)

        expected_header = render_board_pins_h(analyze_project(normal_dir))
        call_prompts: list[str] = []

        def _fake_pins_only_client(messages):
            call_prompts.append(messages[0]["content"])
            return {
                "content": f"```c\n/* LLM-PINS-PARTIAL */\n{expected_header}\n```",
                "model": "deepseek-chat",
                "latency_ms": 30,
            }

        with patch("pinbridge_eda.web.service.make_openai_client", return_value=_fake_pins_only_client):
            code, res = self._post_json(
                "/api/generate",
                {
                    "project_path": str(normal_dir),
                    "use_llm": True,
                    "llm_targets": ["pins"],
                },
            )

        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        self.assertEqual(len(call_prompts), 1)
        self.assertIn("board_pins.h", call_prompts[0])
        llm_info = res.get("llm") or {}
        self.assertEqual(llm_info.get("targets"), ["pins"])
        self.assertEqual(llm_info.get("generated_files"), ["pins"])
        art = res["artifacts"]
        self.assertIn("/* LLM-PINS-PARTIAL */", art["board_pins_h"])
        self.assertIn("生成来源：大模型辅助生成", art["board_pins_h"])
        self.assertIn("本机按原理图网表提取（非大模型生成）", art["bringup_test_c"])
        self.assertIn("本机模板渲染报告", art["report_md"])
        self.assertIn("deepseek-chat", art["report_md"])
        self.assertNotIn("非大模型生成", art["report_md"])

    def test_advanced_features_parallel_requests_and_bom_aggregation(self) -> None:
        import concurrent.futures
        from pinbridge_eda.llm_client import build_advanced_feature_prompt
        from pinbridge_eda.topology_engine import analyze_project

        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        ana = analyze_project(normal_dir, include_layout_preview=True)
        bom_msgs = build_advanced_feature_prompt("bom_optimize", ana)
        bom_user = bom_msgs[-1]["content"]
        self.assertIn('"bom_groups"', bom_user)
        self.assertNotIn('"signal_pins"', bom_user)

        from pinbridge_eda.firmware_gen import render_board_pins_h

        drv_msgs = build_advanced_feature_prompt("peripheral_driver", ana, board_pins_h=render_board_pins_h(ana))
        drv_sys = drv_msgs[0]["content"]
        drv_user = drv_msgs[-1]["content"]
        self.assertIn('"peripherals_summary"', drv_user)
        self.assertIn('"dedicated_non_gpio_pins"', drv_user)
        self.assertIn('"software_gpio"', drv_user)
        self.assertNotIn('"signal_pins"', drv_user)
        self.assertIn("BOOT0", drv_sys)
        self.assertIn("software_gpio: false", drv_sys)
        self.assertIn("严禁对所有 `software_gpio: false` 的专用硬件脚", drv_sys)
        self.assertIn("只读注释", drv_sys)

        save_code, _ = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "deepseek",
                "api_key": "sk-parallel-test-4455",
                "models": ["deepseek-chat"],
                "selected_model": "deepseek-chat",
            },
        )
        self.assertEqual(save_code, 200)

        def _fake_parallel_client(messages):
            sys_txt = messages[0]["content"]
            if "上电前安全核查清单" in sys_txt:
                return {"content": "> 结果仅供参考，通电与打样前请人工复核。\n\n## 安全核查并发返回", "model": "deepseek-chat", "latency_ms": 20}
            if "外设驱动模板" in sys_txt:
                return {"content": '```c\n#include "board_pins.h"\n/* 并行驱动模板 */\nvoid par_drv(void) {}\n```', "model": "deepseek-chat", "latency_ms": 20}
            return {"content": "> 结果仅供参考，通电与打样前请人工复核。\n\n## BOM 聚合优化并发返回", "model": "deepseek-chat", "latency_ms": 20}

        fids = ("power_safety", "peripheral_driver", "bom_optimize")
        with patch("pinbridge_eda.web.service.make_openai_client", return_value=_fake_parallel_client):
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                futs = {
                    fid: pool.submit(
                        self._post_json,
                        "/api/advanced-feature",
                        {"project_path": str(normal_dir), "feature_id": fid},
                    )
                    for fid in fids
                }
                results = {fid: fut.result(timeout=15) for fid, fut in futs.items()}

        self.assertEqual(results["power_safety"][0], 200)
        self.assertIn("安全核查并发返回", results["power_safety"][1]["content"])
        self.assertIn("生成来源", results["power_safety"][1]["content"])
        self.assertEqual(results["peripheral_driver"][0], 200)
        self.assertIn("并行驱动模板", results["peripheral_driver"][1]["content"])
        self.assertIn("生成来源：大模型辅助生成", results["peripheral_driver"][1]["content"])
        self.assertEqual(results["bom_optimize"][0], 200)
        self.assertIn("BOM 聚合优化并发返回", results["bom_optimize"][1]["content"])
        self.assertIn("生成来源", results["bom_optimize"][1]["content"])

    def test_chat_completion_sse_stream_and_friendly_timeout_error(self) -> None:
        from pinbridge_eda.llm_client import LlmClientError, chat_completion

        sse_lines = [
            b'data: {"model":"deepseek-reasoner","choices":[{"delta":{"reasoning_content":"thinking..."}}]}\n',
            b'data: {"model":"deepseek-reasoner","choices":[{"delta":{"content":"```c\\n"}}]}\n',
            b'data: {"model":"deepseek-reasoner","choices":[{"delta":{"content":"#define TEST 1\\n```"}}]}\n',
            b"data: [DONE]\n",
        ]

        class _SseResp:
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}

            def __init__(self) -> None:
                self._idx = 0

            def readline(self) -> bytes:
                if self._idx >= len(sse_lines):
                    return b""
                line = sse_lines[self._idx]
                self._idx += 1
                return line

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        class _SseOpener:
            def open(self, _req, timeout=180):
                return _SseResp()

        with patch("pinbridge_eda.llm_client.urllib.request.build_opener", return_value=_SseOpener()):
            res = chat_completion(
                "https://api.deepseek.com/v1",
                "sk-sse-test",
                "deepseek-reasoner",
                [{"role": "user", "content": "hi"}],
            )
        self.assertEqual(res["model"], "deepseek-reasoner")
        self.assertIn("#define TEST 1", res["content"])
        self.assertNotIn("thinking...", res["content"])

        class _TimeoutOpener:
            def open(self, _req, timeout=180):
                raise TimeoutError("The read operation timed out")

        with patch("pinbridge_eda.llm_client.urllib.request.build_opener", return_value=_TimeoutOpener()):
            with self.assertRaises(LlmClientError) as ctx:
                chat_completion(
                    "https://api.deepseek.com/v1",
                    "sk-timeout-test",
                    "deepseek-reasoner",
                    [{"role": "user", "content": "hi"}],
                    timeout_sec=180,
                    retry_policy="none",
                )
        err_msg = str(ctx.exception)
        self.assertIn("无任何新数据返回", err_msg)
        self.assertNotIn("The read operation timed out", err_msg)
        self.assertNotIn("sk-timeout-test", err_msg)

        # 验证流式默认 (max_total_sec=None) 只要还在持续输出就不会被中断
        import time as _time

        continuing_chunks = [
            b'data: {"model":"slow-model","choices":[{"delta":{"reasoning_content":"step 1"}}]}\n',
            b'data: {"model":"slow-model","choices":[{"delta":{"content":"PART_A_"}}]}\n',
            b'data: {"model":"slow-model","choices":[{"delta":{"content":"PART_B"}}]}\n',
            b"data: [DONE]\n",
        ]

        class _ContinuingSlowResp:
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}

            def __init__(self) -> None:
                self._idx = 0

            def readline(self) -> bytes:
                if self._idx >= len(continuing_chunks):
                    return b""
                _time.sleep(0.02)
                line = continuing_chunks[self._idx]
                self._idx += 1
                return line

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        class _ContinuingSlowOpener:
            def open(self, _req, timeout=120):
                return _ContinuingSlowResp()

        with patch("pinbridge_eda.llm_client.urllib.request.build_opener", return_value=_ContinuingSlowOpener()):
            cont_res = chat_completion(
                "https://api.deepseek.com/v1",
                "sk-cont-test",
                "slow-model",
                [{"role": "user", "content": "hi"}],
            )
        self.assertEqual(cont_res["content"], "PART_A_PART_B")

        # 若显式传入 max_total_sec，则在超出总预算时立刻熔断止损
        class _SlowStreamResp:
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}

            def readline(self) -> bytes:
                _time.sleep(0.03)
                return b'data: {"model":"slow-model","choices":[{"delta":{"reasoning_content":"still thinking"}}]}\n'

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        class _SlowStreamOpener:
            def open(self, _req, timeout=120):
                return _SlowStreamResp()

        with patch("pinbridge_eda.llm_client.urllib.request.build_opener", return_value=_SlowStreamOpener()):
            with self.assertRaises(LlmClientError) as dl_ctx:
                chat_completion(
                    "https://api.deepseek.com/v1",
                    "sk-deadline-test",
                    "slow-model",
                    [{"role": "user", "content": "hi"}],
                    timeout_sec=30,
                    max_total_sec=0.05,
                    retry_policy="none",
                )
        self.assertIn("总耗时超过", str(dl_ctx.exception))

        # 验证 kimi-k3 等模型不支持 temperature=0.1 返回 400 时自动剥离 temperature 并重发成功
        import io as _io
        import urllib.error as _uerr

        seen_bodies: list[dict] = []

        class _TempOkResp:
            headers = {"Content-Type": "application/json"}

            def read(self) -> bytes:
                return json.dumps({"model": "kimi-k3", "choices": [{"message": {"content": "OK_NO_TEMP"}}]}).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        class _TempFallbackOpener2:
            def open(self, req, timeout=120):
                body = json.loads(req.data.decode("utf-8"))
                seen_bodies.append(body)
                if "temperature" in body:
                    raise _uerr.HTTPError(
                        req.full_url,
                        400,
                        "Bad Request",
                        {},
                        _io.BytesIO(b'{"error":{"message":"Parameter \'temperature\'=0.1 is not supported for kimi-k3 model."}}'),
                    )
                return _TempOkResp()

        with patch("pinbridge_eda.llm_client.urllib.request.build_opener", return_value=_TempFallbackOpener2()):
            temp_res = chat_completion(
                "https://api.moonshot.cn/v1",
                "sk-kimi-test",
                "kimi-k3",
                [{"role": "user", "content": "hi"}],
                retry_policy="none",
            )
        self.assertEqual(temp_res["content"], "OK_NO_TEMP")
        self.assertEqual(len(seen_bodies), 2)
        self.assertIn("temperature", seen_bodies[0])
        self.assertNotIn("temperature", seen_bodies[1])

    def test_web_supports_epro2_archive_even_in_large_parent_dir(self) -> None:
        from test_eprj3_parser import TestEprj3Parser

        epru_text = TestEprj3Parser()._build_synthetic_epru_text("WebEpro2")
        cluttered_dir = Path(self._tmp.name) / "downloads_like"
        cluttered_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(2005):
            (cluttered_dir / f"junk_{idx}.txt").write_bytes(b"x")

        epro2_file = cluttered_dir / "WebEpro2.epro2"
        with zipfile.ZipFile(epro2_file, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("project2.json", json.dumps({"title": "WebEpro2"}))
            zf.writestr("WebEpro2.epru", epru_text)

        # 1) 即使父目录有 2005 个文件，直接传入 .epro2 单文件也应顺利分析而不触发目录文件数拦截
        code, res = self._post_json("/api/analyze", {"project_path": str(epro2_file)})
        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["analysis"]["component_count"], 2)

        # 2) /api/generate 与 /api/highlight（离线提示）
        g_code, g_res = self._post_json("/api/generate", {"project_path": str(epro2_file)})
        self.assertEqual(g_code, 200, g_res)
        self.assertTrue(g_res["ok"])

        h_code, h_res = self._post_json("/api/highlight", {"components": ["U1"], "project_path": str(epro2_file)})
        self.assertEqual(h_code, 200, h_res)
        self.assertFalse(h_res["ok"])
        self.assertTrue(h_res["offline"])
        self.assertIn(".epro2", h_res["message"])

        # 3) 损坏 .epro2 返回 HTTP 400 + 结构化错误码
        bad_epro2 = cluttered_dir / "broken.epro2"
        bad_epro2.write_bytes(b"not-a-zip")
        b_code, b_res = self._post_json("/api/analyze", {"project_path": str(bad_epro2)})
        self.assertEqual(b_code, 400)
        self.assertFalse(b_res["ok"])
        self.assertEqual(b_res["code"], "EPRO2_CORRUPTED")

    def test_offline_locate_boundary_prevents_flicker(self) -> None:
        from test_eprj3_parser import TestEprj3Parser

        # 1) examples/02 轻量离线样例：client_sync_capability.supported 必须为 False
        ex02 = ROOT / "examples" / "02_faulty_diagnostics_board"
        c2, r2 = self._post_json("/api/analyze", {"project_path": str(ex02)})
        self.assertEqual(c2, 200)
        cap2 = r2.get("client_sync_capability") or {}
        self.assertFalse(cap2.get("supported"))
        self.assertIn("离线样例", cap2.get("reason", ""))

        # 2) 含完整 profile.sheets 的真实 .eprj3 工程：supported 为 True
        full_dir = Path(self._tmp.name) / "FullSyncBoard"
        (full_dir / "sch" / "MainSch").mkdir(parents=True, exist_ok=True)
        (full_dir / "FullSyncBoard.eprj3").write_text(
            json.dumps({"name": "FullSyncBoard", "format": "folder", "profile": {"sheets": {"s1": {"title": "P1"}}}}),
            encoding="utf-8",
        )
        (full_dir / "sch" / "MainSch" / "P1.esch2").write_text(
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|\n'
            '{"type":"COMPONENT","ticket":2,"id":"c1"}||{"x":0,"y":0}|\n'
            '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"c1","key":"Designator","value":"R1"}|\n',
            encoding="utf-8",
        )
        c_full, r_full = self._post_json("/api/analyze", {"project_path": str(full_dir)})
        self.assertEqual(c_full, 200)
        self.assertTrue((r_full.get("client_sync_capability") or {}).get("supported"))

        # 3) 合成 .epro2 归档：supported 为 False
        epru_text = TestEprj3Parser()._build_synthetic_epru_text("CapEpro2")
        epro2_path = Path(self._tmp.name) / "CapEpro2.epro2"
        with zipfile.ZipFile(epro2_path, "w") as zf:
            zf.writestr("CapEpro2.epru", epru_text)
        c_ep, r_ep = self._post_json("/api/analyze", {"project_path": str(epro2_path)})
        self.assertEqual(c_ep, 200)
        cap_ep = r_ep.get("client_sync_capability") or {}
        self.assertFalse(cap_ep.get("supported"))
        self.assertIn(".epro2", cap_ep.get("reason", ""))

        # 4) 前端静态断言：必须存在防闪烁同步判断与局部更新逻辑，不在诊断定位点击中无条件调 syncToEda
        app_js = read_workbench(SRC / "pinbridge_eda" / "web" / "static")
        self.assertIn("function getEdaSyncAvailability()", app_js)
        self.assertIn("function updateCheckLocateVisuals()", app_js)
        self.assertIn("avail.canAutoSync", app_js)
        self.assertIn("avail.canManualSync", app_js)
        self.assertIn("仅画布预览", app_js)
        diag_click_m = re.search(r'\$\("diagList"\)\.addEventListener\("click"[\s\S]{0,900}?\}\);', app_js)
        self.assertIsNotNone(diag_click_m)
        diag_block = diag_click_m.group(0)
        self.assertIn("updateCheckLocateVisuals()", diag_block)
        self.assertNotIn("renderCheckPage()", diag_block)
        self.assertIn("avail.canAutoSync", diag_block)

    def test_storage_permission_retry_and_web_gates_and_isolation(self) -> None:
        """蓝图 #12(Web门禁) & #14：os.replace 遇 PermissionError 重试、高级驱动阻断故障板、生成目录隔离与透传 verification_level、空连接测试判失败。"""
        from pinbridge_eda.web import service, storage

        # 1) storage._write_json 对 Windows 瞬时 PermissionError 进行退避重试
        target_json = storage.get_data_dir() / "retry_test.json"
        real_replace = storage.os.replace
        calls = {"n": 0}

        def _flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError("simulated AV lock")
            return real_replace(src, dst)

        with patch.object(storage.os, "replace", side_effect=_flaky_replace), patch.object(storage.time, "sleep"):
            storage._write_json(target_json, {"ok": True})
        self.assertEqual(calls["n"], 3)
        self.assertEqual(json.loads(target_json.read_text(encoding="utf-8")), {"ok": True})

        # 2) run_generate 透传 verification_level 且同名目录工程生成输出目录互相隔离
        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        g1 = service.run_generate(str(ex01))
        g2 = service.run_generate(str(ex01))
        self.assertIn(g1.get("verification_level"), ("compiled", "static_only"))
        self.assertNotEqual(g1.get("output_dir"), g2.get("output_dir"))

        # 3) 故障板调用 peripheral_driver 高级功能被门禁阻断
        save_code, _ = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "deepseek",
                "api_key": "sk-gate-adv-test-001",
                "models": ["deepseek-chat"],
                "selected_model": "deepseek-chat",
            },
        )
        self.assertEqual(save_code, 200)
        ex02 = ROOT / "examples" / "02_faulty_diagnostics_board"
        adv_code, adv_res = self._post_json(
            "/api/advanced-feature",
            {"project_path": str(ex02), "feature_id": "peripheral_driver"},
        )
        self.assertEqual(adv_code, 400)
        self.assertFalse(adv_res["ok"])

        # 4) 模型连接测试返回空正文必须判定 ok=False
        models_store = storage.load_models_store()
        active_id = models_store["active"]["id"]
        with patch("pinbridge_eda.web.service.make_openai_client", return_value=lambda _m: {"content": "   ", "model": "deepseek-chat", "latency_ms": 12}):
            t_code, t_res = self._post_json("/api/models", {"action": "test", "id": active_id})
        self.assertEqual(t_code, 200)
        self.assertFalse(t_res["ok"])
        self.assertIn("为空", t_res["message"])

    def test_generate_exposes_verification_breakdown(self) -> None:
        """P0.5：/api/generate 返回 6 项独立分项验证结果矩阵。"""
        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        code, res = self._post_json("/api/generate", {"project_path": str(ex01)})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        bd = res.get("verification_breakdown")
        self.assertIsInstance(bd, dict)
        for key in ("netlist_coverage", "gpio_mapping", "polarity_and_mux", "c_syntax", "target_sdk_build", "hardware_validation", "bringup_mode_summary"):
            self.assertIn(key, bd)
        self.assertEqual(bd["target_sdk_build"]["status"], "not_executed")
        self.assertEqual(bd["hardware_validation"]["status"], "not_executed")

    def test_pin_overrides_end_to_end_and_reset(self) -> None:
        """P1-1：/api/analyze 返回 pin_review，/api/pin-overrides 持久生效且不写入原工程。"""
        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        before_files = sorted(str(p.relative_to(ex01)) for p in ex01.rglob("*"))

        ac, ares = self._post_json("/api/analyze", {"project_path": str(ex01)})
        self.assertEqual(ac, 200)
        pr = ares.get("pin_review")
        self.assertIsInstance(pr, dict)
        self.assertGreater(len(pr.get("rows") or []), 0)
        target_row = next(r for r in pr["rows"] if r["role"] in {"LED", "BUTTON"})

        status, old = self._post_json("/api/generate", {"project_path": str(ex01)})
        self.assertEqual(status, 200)
        sc, sres = self._post_json(
            "/api/pin-overrides",
            {
                "project_path": str(ex01),
                "entries": [
                    {
                        "pin_num": target_row["pin_num"],
                        "role": target_row["role"],
                        "active_polarity": "ACTIVE_LOW",
                        "exclude_bringup": True,
                        "confirmed": True,
                    }
                ],
            },
        )
        self.assertEqual(sc, 200)
        self.assertTrue(sres["ok"])
        updated_row = next(r for r in sres["pin_review"]["rows"] if r["pin_num"] == target_row["pin_num"])
        self.assertTrue(updated_row["user_overridden"])
        self.assertTrue(updated_row["exclude_bringup"])

        item = {"filename": "bringup_test.c", "content": old["artifacts"]["bringup_test_c"], "is_llm": False}
        export = {"project_path": str(ex01), "files": [item]}
        for source in (export, item):
            source["config_version"] = old["config_version"]
            status, body = self._post_json("/api/export-zip", export)
            self.assertEqual(status, 409)
            self.assertEqual(body["code"], "STALE_LOCAL_ARTIFACTS")
            del source["config_version"]

        gc, gres = self._post_json("/api/generate", {"project_path": str(ex01)})
        self.assertEqual(gc, 200)
        self.assertTrue(gres["ok"])
        self.assertEqual(gres["pin_overrides_summary"]["excluded_count"], 1)
        self.assertIn("已按用户确认排除自检引脚", gres["artifacts"]["bringup_test_c"])

        item.update(content=gres["artifacts"]["bringup_test_c"], config_version=gres["config_version"])
        export["config_version"] = gres["config_version"]
        self.assertEqual(self._post_raw("/api/export-zip", export)[0], 200)

        rc, rres = self._post_json("/api/pin-overrides", {"project_path": str(ex01), "reset": True})
        self.assertEqual(rc, 200)
        self.assertFalse(rres["pin_review"]["has_saved_overrides"])

        after_files = sorted(str(p.relative_to(ex01)) for p in ex01.rglob("*"))
        self.assertEqual(before_files, after_files)

    def test_pin_override_and_hal_change_invalidate_stale_ai_in_node(self) -> None:
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("Node unavailable")
        js = read_workbench(get=self._get)
        self.assertIn("  init();", js)
        checks = r"""
const assert = require('node:assert/strict');
const nodes = {};
const notices = [];
globalThis.document = {
  addEventListener(){}, querySelectorAll(){return [];},
  getElementById(id) {
    return nodes[id] ||= {
      value: '', dataset: {}, closest(){return null;}, style: {},
      addEventListener(k, fn){ this[k] = fn; },
      querySelectorAll(){ return []; },
      classList: { toggle(){}, add(){}, remove(){} },
      setAttribute(k, v){ this[k] = v; },
      removeAttribute(k){ delete this[k]; }
    };
  }
};
const oldCode = 'return pinbridge_spi_probe(PIN_SPI1_CS_NUM);';
const newCode = '/* SPI1 skipped */';
const row = {pin_num:'2', role:'SPI', net:'SPI1_CS', active_polarity:'UNKNOWN'};
const exported = () => collectExportableFiles().find(f=>f.id==='bringup')?.content;
const renderActualCodePage = renderCodePage;
renderCheckPage = renderCodePage = () => {};
toast = (msg) => notices.push(msg);

(async () => {
  S.projectPath = 'sample';
  S.analyzeData = {analysis:{project_name:'demo'}, pin_review:{rows:[row]}};
  S.generateData = {ok:true, config_version:'v1', artifacts:{bringup_test_c:'/* old local */'}};
  S.pinReviewDraft = {'2':{exclude_bringup:true}};
  S.advCache['sample::::power_safety'] = {content:'old adv', model:'mock', config_version:'v1'};
  let submitted;
  Api.savePinOverrides = async (path, entries, reset) => {
    submitted = {entries, reset};
    return {pin_review:{rows:entries}, ai_cache_invalidated:true, config_version:'v2'};
  };
  Api.generate = async () => ({ok:true, config_version:'v2', ai_cache_invalidated:true, artifacts:{bringup_test_c:newCode}});
  bindEvents();

  // 1) 保存引脚排除：作废旧 AI 代码、清高级缓存、切回确定性代码导出并提示
  mergeLlmGenerateResult({ok:true, config_version:'v1', artifacts:{bringup_test_c:oldCode}}, ['bringup'], 'mock');
  S.fileViewMode.bringup = 'llm';
  assert.equal(exported(), oldCode);
  $('btnPinReviewSave').click();
  await new Promise(r => setImmediate(r));
  assert.equal(submitted.entries[0].exclude_bringup, true);
  assert.equal(S.generateData.artifacts.bringup_test_c, newCode);
  assert.equal(S.llmGenerateData, null);
  assert.equal(S.fileViewMode.bringup, 'local');
  assert.equal(exported(), newCode);
  assert.equal(Object.keys(S.advCache).length, 0);
  assert.ok(notices.some(m => m.includes('失效')));

  // 2) 重置引脚确认：同样作废旧 AI 代码并切回确定性代码
  notices.length = 0;
  mergeLlmGenerateResult({ok:true, config_version:'v2', artifacts:{bringup_test_c:oldCode}}, ['bringup'], 'mock');
  S.fileViewMode.bringup = 'llm';
  $('btnPinReviewReset').click();
  await new Promise(r => setImmediate(r));
  assert.equal(submitted.reset, true);
  assert.equal(S.llmGenerateData, null);
  assert.equal(S.fileViewMode.bringup, 'local');
  assert.equal(exported(), newCode);
  assert.ok(notices.some(m => m.includes('失效')));

  // 3) 切换 HAL 目标：作废旧 AI 代码并切回确定性代码
  notices.length = 0;
  mergeLlmGenerateResult({ok:true, config_version:'v2', artifacts:{bringup_test_c:oldCode}}, ['bringup'], 'mock');
  S.fileViewMode.bringup = 'llm';
  $('halTargetSel').value = 'stm32';
  $('halTargetSel').change();
  await new Promise(r => setImmediate(r));
  assert.equal(S.halTarget, 'stm32');
  assert.equal(S.llmGenerateData, null);
  assert.equal(S.fileViewMode.bringup, 'local');
  assert.equal(exported(), newCode);
  assert.ok(notices.some(m => m.includes('失效')));

  // 4) 二次 AI 生成失败：清除失败目标旧源码，不留“旧源码配新校验日志”
  mergeLlmGenerateResult({ok:true, config_version:'v3', artifacts:{bringup_test_c:'/* valid ai */', verify_trace_raw:'old log'}}, ['bringup'], 'mock');
  S.fileViewMode.bringup = 'llm';
  assert.equal(exported(), '/* valid ai */');
  mergeLlmGenerateResult({
    ok:false, config_version:'v3',
    llm:{source_ok:false, generated_files:[]},
    artifacts:{bringup_test_c:'/* bad ai */', verify_trace_raw:'new failed log'}
  }, ['bringup'], 'mock');
  assert.equal(S.llmGeneratedKeys.bringup, undefined);
  assert.equal(S.fileViewMode.bringup, 'local');
  assert.equal(exported(), newCode);
  assert.equal(S.llmGenerateData.artifacts.verify_trace_raw, 'new failed log');

  renderCodePage = renderActualCodePage;
  S.analyzeData.analysis.project_health = {has_schematics:true};
  renderCompilerHint = renderExportToolbar = () => {};
  S.file = 'bringup';
  S.halTarget = 'generic';
  const sel = $('halTargetSel');
  const pending = [];
  Api.generate = () => new Promise((resolve, reject) => pending.push({resolve, reject}));
  const switchTo = target => { sel.value = target; sel.change(); return pending.shift(); };
  const flush = () => new Promise(r => setImmediate(r));
  const bundle = name => ({ok:true, config_version:name, artifacts:{bringup_test_c:name}});
  const slow = switchTo('stm32');
  assert.equal(S.halSwitching, true);
  assert.ok(!sel.disabled);
  assert.ok($('fName').innerHTML.includes('切换 HAL 中…'));
  switchTo('generic').resolve(bundle('generic'));
  await flush();
  slow.resolve(bundle('stm32'));
  await flush();
  assert.equal(S.halSwitching, false);
  assert.equal(S.generateData.artifacts.bringup_test_c, 'generic');
  assert.equal(S.configVersion, 'generic');
  assert.equal($('codeBox').dataset.raw, 'generic');
  assert.ok(!$('fName').innerHTML.includes('切换 HAL 中…'));

  const oldProject = switchTo('stm32');
  ++S.loadSeq;
  S.projectPath = 'another';
  S.halSwitching = false;
  S.halTarget = 'generic';
  S.generateData = bundle('another');
  oldProject.resolve(bundle('obsolete'));
  await flush();
  assert.equal(S.generateData.config_version, 'another');

  switchTo('stm32').reject(new Error('failed'));
  await flush();
  assert.equal(S.halTarget, 'generic');
  assert.equal(sel.value, 'generic');
  assert.equal(S.halSwitching, false);
  assert.equal(notices.at(-1), 'failed');

  S.analyzeData.pin_review = {rows:[row]};
  S.pinReviewDraft = {'2':{exclude_bringup:true}};
  S.generateData = bundle(oldCode);
  assert.equal(exported(), oldCode);
  $('btnPinReviewSave').click();
  await flush();
  assert.equal(submitted.entries[0].exclude_bringup, true);
  assert.equal(S.generateData, null);
  assert.deepEqual(collectExportableFiles(), []);
  pending.shift().reject(new Error('generation failed'));
  await flush();
  assert.equal(S.generateData, null);
  assert.deepEqual(collectExportableFiles(), []);
  assert.equal(S.llmStatusKind, 'bad');
  assert.ok(notices.at(-1).includes('旧代码已作废'));
  $('btnPinReviewSave').click();
  await flush();
  pending.shift().resolve(bundle(newCode));
  await flush();
  assert.equal(exported(), newCode);

  const save = Api.savePinOverrides;
  for (const reset of [false, true]) {
    for (const timing of ['first', 'last', 'late failure']) {
      S.analyzeData.pin_review = {rows:[row]};
      S.pinReviewDraft = reset ? {} : {'2':{exclude_bringup:true}};
      S.configVersion = 'v1';
      S.generateData = {...bundle('v1'), artifacts:{bringup_test_c:oldCode}};
      S.halTarget = 'generic';
      const hal = switchTo('stm32');
      $(reset ? 'btnPinReviewReset' : 'btnPinReviewSave').click();
      await flush();
      assert.equal(submitted.reset, reset);
      if (!reset) assert.equal(submitted.entries[0].exclude_bringup, true);
      const regen = pending.shift();
      const assertCurrent = () => {
        assert.equal(S.configVersion, 'v2');
        assert.equal(S.halTarget, 'stm32');
        assert.equal(sel.value, 'stm32');
        assert.equal(S.halSwitching, false);
        assert.ok(!$('fName').innerHTML.includes('切换 HAL 中…'));
      };
      assertCurrent();
      if (timing === 'first') {
        hal.resolve({...bundle('v1'), artifacts:{bringup_test_c:oldCode}});
        await flush();
        assertCurrent();
        assert.deepEqual(collectExportableFiles(), []);
      }
      regen.resolve({...bundle('v2'), artifacts:{bringup_test_c:newCode}});
      await flush();
      if (timing === 'last') hal.resolve({...bundle('v1'), artifacts:{bringup_test_c:oldCode}});
      if (timing === 'late failure') hal.reject(new Error('obsolete HAL failure'));
      await flush();
      assertCurrent();
      assert.equal($('codeBox').dataset.raw, newCode);
      assert.equal(exported(), newCode);
      assert.ok(!collectExportableFiles().some(f => f.content.includes(oldCode)));
    }
  }

  for (const button of ['btnPinReviewSave', 'btnPinReviewReset']) {
    for (const stage of ['save', 'generate']) {
      for (const fail of [false, true]) {
        S.projectPath = 'A';
        Api.savePinOverrides = stage === 'save' ? Api.generate : save;
        $(button).click();
        await flush();
        const late = pending.shift();
        ++S.loadSeq;
        S.projectPath = 'B';
        const b = S.generateData = bundle('B');
        S.configVersion = 'B';
        S.llmStatusText = 'B ready';
        notices.length = 0;
        if (fail) late.reject(new Error('A failed'));
        else late.resolve(bundle('A'));
        await flush();
        assert.equal(pending.length, 0);
        assert.equal(S.generateData, b);
        assert.equal(exported(), 'B');
        assert.equal(S.configVersion, 'B');
        assert.equal(S.llmStatusText, 'B ready');
        assert.deepEqual(notices, []);
      }
    }
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        result = subprocess.run(
            [node, "-"], input=node_workbench(js, checks),
            encoding="utf-8", capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_backend_invalidates_stale_ai_and_blocks_stale_export_zip(self) -> None:
        from pinbridge_eda.firmware_gen import render_board_pins_h
        from pinbridge_eda.topology_engine import analyze_project

        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        analysis = analyze_project(ex01)
        valid_header = render_board_pins_h(analysis)
        valid_bringup = '#include "board_pins.h"\nint main(void) { return 0; }\n'
        target_pin = next(p for p in analysis["mcu"]["pins"] if p.get("net") and p.get("role") in {"LED", "BUTTON"})

        # 配置 mock 模型
        sc, _ = self._post_json(
            "/api/models",
            {
                "action": "save",
                "kind": "preset",
                "preset": "deepseek",
                "api_key": "sk-stale-ai-test-001",
                "models": ["deepseek-chat"],
                "selected_model": "deepseek-chat",
            },
        )
        self.assertEqual(sc, 200)

        def _fake_ok_client(messages):
            if "bringup_test.c" in messages[0]["content"]:
                return {"content": "```c\n" + valid_bringup + "```", "model": "deepseek-chat", "latency_ms": 10}
            return {"content": "```c\n" + valid_header + "```", "model": "deepseek-chat", "latency_ms": 10}

        # 1) 先生成有效 AI bringup 代码，此时导出带 is_llm=True 应返回 200
        with patch("pinbridge_eda.web.service.make_openai_client", return_value=_fake_ok_client):
            gc, g_ai = self._post_json(
                "/api/generate",
                {"project_path": str(ex01), "use_llm": True, "llm_targets": ["bringup"]},
            )
        self.assertEqual(gc, 200, g_ai)
        self.assertTrue(g_ai["ok"])
        ai_ver = g_ai["config_version"]
        ai_src = g_ai["artifacts"]["bringup_test_c"]
        ok_status, _hdrs, ok_zip = self._post_raw(
            "/api/export-zip",
            {
                "board_name": "01",
                "view_label": "deepseek-chat",
                "project_path": str(ex01),
                "hal_target": "generic",
                "config_version": ai_ver,
                "files": [
                    {
                        "file_id": "bringup",
                        "filename": "bringup_test.c",
                        "content": ai_src,
                        "is_llm": True,
                        "config_version": ai_ver,
                    }
                ],
            },
        )
        self.assertEqual(ok_status, 200)
        self.assertGreater(len(ok_zip), 0)

        # 2) 保存引脚排除 -> 服务端缓存立刻失效，导出旧 AI 代码必须被 HTTP 409 拒绝
        pc, p_res = self._post_json(
            "/api/pin-overrides",
            {
                "project_path": str(ex01),
                "entries": [
                    {
                        "pin_num": target_pin["pin_num"],
                        "role": target_pin["role"],
                        "active_polarity": "ACTIVE_LOW",
                        "exclude_bringup": True,
                        "confirmed": True,
                    }
                ],
            },
        )
        self.assertEqual(pc, 200)
        self.assertTrue(p_res["ai_cache_invalidated"])
        stale_code, stale_body = self._post_json(
            "/api/export-zip",
            {
                "board_name": "01",
                "view_label": "deepseek-chat",
                "project_path": str(ex01),
                "hal_target": "generic",
                "config_version": ai_ver,
                "files": [
                    {
                        "file_id": "bringup",
                        "filename": "bringup_test.c",
                        "content": ai_src,
                        "is_llm": True,
                        "config_version": ai_ver,
                    }
                ],
            },
        )
        self.assertEqual(stale_code, 409)
        self.assertEqual(stale_body["code"], "STALE_AI_ARTIFACTS")
        self.assertTrue(stale_body["ai_cache_invalidated"])

        # 3) 重置确认 + 重新生成 AI + 切换 HAL -> 旧 AI 再次被 HTTP 409 拒绝
        rc, r_res = self._post_json("/api/pin-overrides", {"project_path": str(ex01), "reset": True})
        self.assertEqual(rc, 200)
        self.assertTrue(r_res["ai_cache_invalidated"])
        with patch("pinbridge_eda.web.service.make_openai_client", return_value=_fake_ok_client):
            gc2, g_ai2 = self._post_json(
                "/api/generate",
                {"project_path": str(ex01), "use_llm": True, "llm_targets": ["bringup"], "hal_target": "generic"},
            )
        self.assertEqual(gc2, 200)
        self.assertTrue(g_ai2["ok"])
        gc_hal, g_hal = self._post_json(
            "/api/generate",
            {"project_path": str(ex01), "use_llm": False, "hal_target": "stm32"},
        )
        self.assertEqual(gc_hal, 200)
        self.assertTrue(g_hal["ai_cache_invalidated"])
        stale_hal_code, stale_hal_body = self._post_json(
            "/api/export-zip",
            {
                "board_name": "01",
                "view_label": "deepseek-chat",
                "project_path": str(ex01),
                "hal_target": "stm32",
                "config_version": g_ai2["config_version"],
                "files": [
                    {
                        "file_id": "bringup",
                        "filename": "bringup_test.c",
                        "content": g_ai2["artifacts"]["bringup_test_c"],
                        "is_llm": True,
                        "config_version": g_ai2["config_version"],
                    }
                ],
            },
        )
        self.assertEqual(stale_hal_code, 409)
        self.assertEqual(stale_hal_body["code"], "STALE_AI_ARTIFACTS")

        # 4) 二次 AI 生成失败：清除对应缓存目标，拒绝导出旧 AI 源码
        with patch("pinbridge_eda.web.service.make_openai_client", return_value=_fake_ok_client):
            gc3, g_ai3 = self._post_json(
                "/api/generate",
                {"project_path": str(ex01), "use_llm": True, "llm_targets": ["bringup"], "hal_target": "generic"},
            )
        self.assertEqual(gc3, 200)
        self.assertTrue(g_ai3["ok"])
        bad_pin_code = '#include "board_pins.h"\nint main(void) { /* syntax error }\n'
        with patch(
            "pinbridge_eda.web.service.make_openai_client",
            return_value=lambda _m: {"content": "```c\n" + bad_pin_code + "```", "model": "deepseek-chat"},
        ):
            gf, g_fail = self._post_json(
                "/api/generate",
                {"project_path": str(ex01), "use_llm": True, "llm_targets": ["bringup"], "hal_target": "generic"},
            )
        self.assertEqual(gf, 200)
        self.assertFalse(g_fail["ok"])
        stale_fail_code, stale_fail_body = self._post_json(
            "/api/export-zip",
            {
                "board_name": "01",
                "view_label": "deepseek-chat",
                "project_path": str(ex01),
                "hal_target": "generic",
                "config_version": g_ai3["config_version"],
                "files": [
                    {
                        "file_id": "bringup",
                        "filename": "bringup_test.c",
                        "content": g_ai3["artifacts"]["bringup_test_c"],
                        "is_llm": True,
                        "config_version": g_ai3["config_version"],
                    }
                ],
            },
        )
        self.assertEqual(stale_fail_code, 409)
        self.assertEqual(stale_fail_body["code"], "STALE_AI_ARTIFACTS")

    def test_css_badge_nowrap_and_no_undefined_theme_vars(self) -> None:
        css = (SRC / "pinbridge_eda" / "web" / "static" / "style.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.chip\{[^}]*white-space\s*:\s*nowrap")
        self.assertRegex(css, r"\.bd-table td:nth-child\(2\)\{[^}]*white-space\s*:\s*nowrap")
        self.assertRegex(css, r"\.pr-table td:nth-child\(7\)\{[^}]*white-space\s*:\s*nowrap")
        for ghost in ("var(--surface)", "var(--muted)", "var(--ink-2"):
            self.assertNotIn(ghost, css, f"style.css 不应残留未定义变量 {ghost}")

    def test_legacy_eprj2_returns_400_with_friendly_guidance(self) -> None:
        """Web /api/analyze 与 /api/pcb/view 传入 .eprj2 时须返回 400 与 LEGACY_EPRJ2_UNSUPPORTED，绝不返回 500。"""
        with tempfile.TemporaryDirectory() as tmp:
            legacy_eprj2 = Path(tmp) / "legacy_local.eprj2"
            legacy_eprj2.write_bytes(b"SQLite format 3\x00dummy")
            for route in ("/api/analyze", "/api/pcb/view"):
                with self.subTest(route=route):
                    code, body = self._post_json(route, {"project_path": str(legacy_eprj2)})
                    self.assertEqual(code, 400, body)
                    self.assertFalse(body.get("ok"))
                    self.assertEqual(body.get("code"), "LEGACY_EPRJ2_UNSUPPORTED")
                    self.assertIn(".epro2", body.get("error", ""))
                    self.assertIn("导出", body.get("error", ""))


if __name__ == "__main__":
    unittest.main()
