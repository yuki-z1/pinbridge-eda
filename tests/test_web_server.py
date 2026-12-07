from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pinbridge_eda.web.server import create_server


class WebServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("PINBRIDGE_HOME")
        os.environ["PINBRIDGE_HOME"] = str(Path(self._tmp.name) / "pinbridge_home")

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

    def test_static_assets_and_decoupling_hygiene(self) -> None:
        for route, expected_mime in [
            ("/", "text/html"),
            ("/style.css", "text/css"),
            ("/app.js", "application/javascript"),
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
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("uncfgList", index_html)
        self.assertNotIn("高级 AI 助手", index_html + app_js)
        self.assertIn("agent-guide-card", index_html)
        self.assertIn("btnCopyAppDir", index_html)
        self.assertIn("btnOpenAppDir", index_html)
        self.assertIn("需接入大模型 · 结果仅供参考，通电与打样前请人工复核", index_html)
        self.assertIn("正在使用", index_html)
        self.assertIn("DeepSeek Harness (dsh)", index_html)
        self.assertIn("高级功能", app_js)
        self.assertIn("上电前安全核查", app_js)
        self.assertIn("外设驱动模板", app_js)
        self.assertIn("BOM 优化与替代建议", app_js)

        external_ref_re = re.compile(
            r"""(?:src|href)\s*=\s*["']https?://|@import\s+url\(["']?https?://|fetch\(\s*["']https?://""",
            re.IGNORECASE,
        )
        for st_file in [static_dir / "index.html", static_dir / "style.css", static_dir / "app.js"]:
            text = st_file.read_text(encoding="utf-8")
            self.assertIsNone(external_ref_re.search(text), f"{st_file.name} 不应包含外部 HTTP/HTTPS CDN 或远程脚本引用")
            self.assertNotIn("sk-demo", text, f"{st_file.name} 不应包含假密钥 Mock 数据")

    def test_status_and_analyze_normal_orphan_and_oversized_guard(self) -> None:
        status, _, raw = self._get("/api/status")
        self.assertEqual(status, 200)
        status_json = json.loads(raw.decode("utf-8"))
        self.assertTrue(status_json["ok"])
        self.assertTrue(status_json["service_ready"])
        self.assertIn("c_compiler_available", status_json)
        self.assertIn("lceda_available", status_json)
        self.assertIn("llm_configured", status_json)
        self.assertEqual(status_json["app_dir"], str(ROOT.resolve()))
        ex_keys = [item["key"] for item in status_json["examples"]]
        ex_names = [item["name"] for item in status_json["examples"]]
        by_key = {item["key"]: item for item in status_json["examples"]}
        self.assertIn("01_normal_stm32_board", ex_keys)
        self.assertTrue(any("示例1" in n for n in ex_names))
        self.assertFalse(by_key["01_normal_stm32_board"]["diff_only"])
        self.assertFalse(by_key["02_faulty_diagnostics_board"]["diff_only"])
        self.assertTrue(by_key["03_revision_v1"]["diff_only"])
        self.assertTrue(by_key["03_revision_v2"]["diff_only"])

        # 正常工程分析：真实坐标 + pcb_skipped + smt_summary
        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        code, res = self._post_json("/api/analyze", {"project_path": str(normal_dir)})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        analysis = res["analysis"]
        self.assertTrue(analysis["pcb_skipped"])
        self.assertGreater(len(analysis["layout_preview"]["components"]), 0)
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
        self.assertEqual(models_json["app_dir"], str(ROOT.resolve()))

        # Mock 系统打开文件夹与置顶调用，确保测试不会真的弹出桌面资源管理器窗口
        with (
            patch("pinbridge_eda.web.service.subprocess.Popen") as mock_popen,
            patch("pinbridge_eda.web.service._bring_explorer_window_to_front", return_value=True) as mock_focus,
        ):
            code, res = self._post_json("/api/open-app-dir", {})
            self.assertEqual(code, 200)
            self.assertTrue(res["ok"])
            self.assertEqual(res["path"], str(ROOT.resolve()))
            self.assertEqual(res["parent_dir"], str(ROOT.resolve().parent))
            self.assertEqual(mock_popen.call_count, 1)
            if sys.platform == "win32":
                self.assertTrue(res["focused"])
                mock_popen.assert_called_once_with(["explorer.exe", f"/select,{ROOT.resolve()}"])
                mock_focus.assert_called_once_with(ROOT.resolve().parent.name)

    def test_home_only_session_status_and_auto_open_highlight(self) -> None:
        normal_dir = ROOT / "examples" / "01_normal_stm32_board"
        home_session = [{"sessionId": "home-only-1", "status": "alive", "path": None}]

        with (
            patch("pinbridge_eda.web.service.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe")),
            patch("pinbridge_eda.web.service.run_cli_command", return_value={"ok": True, "stdout_preview": ["lceda-pro V4.1.126"]}),
            patch("pinbridge_eda.web.service.list_sessions", return_value=home_session),
        ):
            status, _, raw = self._get("/api/status")
            self.assertEqual(status, 200)
            st_json = json.loads(raw.decode("utf-8"))
            self.assertTrue(st_json["eda"]["home_only"])
            self.assertFalse(st_json["eda"]["connected"])
            self.assertIsNone(st_json["eda"]["active_session_id"])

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


if __name__ == "__main__":
    unittest.main()
