"""针对 eda_bridge 会话管理、invoke 参数拼装与高亮逻辑的单元测试。"""

from __future__ import annotations

import io
import json
import subprocess
from contextlib import redirect_stdout
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import cli, cli_probe
from pinbridge_eda.eda_bridge import (
    LcedaBridgeError,
    ensure_schematic_open,
    find_matching_session,
    get_editor_environment,
    has_client_project_profile,
    highlight_targets,
    invoke,
    list_sessions,
    resolve_project_file,
)


class TestEdaBridge(unittest.TestCase):
    def test_zoom_after_selection_with_empty_id_readback(self):
        import shutil

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")

        def invoke_js(session, code, args):
            script = """
            const __CLI__ = {args: %s};
            let calls = 0;
            const eda = {
              sch_SelectControl: {
                doCrossProbeSelect: async () => false,
                doSelectPrimitives: async () => true,
                getSelectedPrimitives_PrimitiveId: async () => []
              },
              dmt_EditorControl: {zoomToSelectedPrimitives: async () => ++calls === 1}
            };
            (async () => { %s })().then(result => console.log(JSON.stringify(result)));
            """ % (json.dumps(args), code)
            return json.loads(subprocess.check_output([node, "-e", script], timeout=10))

        with patch("pinbridge_eda.eda_bridge.invoke", side_effect=invoke_js):
            result = highlight_targets("board", nets=["N"], primitive_ids=["id"], zoom=True)
        self.assertTrue(result["selected"])
        self.assertFalse(result["crossProbed"])
        self.assertEqual(result["selectedCount"], 0)
        self.assertTrue(result["zoomAttempted"])
        self.assertTrue(result["zoomed"])

    def test_command_failure_and_no_open_replay(self) -> None:
        exe = Path("mock.exe")
        with patch.object(cli_probe.os, "name", "nt"), patch("subprocess.Popen") as popen, patch("subprocess.run"):
            proc = popen.return_value
            proc.communicate.side_effect = subprocess.TimeoutExpired("open", 1)
            result = cli_probe.run_cli_command(exe, ["open"])
            self.assertTrue(result["timeout"])
            self.assertFalse(result["ok"])
            self.assertEqual(result["returncode"], -1)
            proc.communicate.side_effect = None
            proc.communicate.return_value = (b"", b"")
            proc.returncode = 0
            popen.reset_mock()
            cli_probe.run_cli_command(exe, ["open"])
            popen.assert_called_once()
            popen.side_effect = OSError("failed")
            self.assertFalse(cli_probe.run_cli_command(exe, ["doctor"])["ok"])
        self.assertEqual(cli_probe._decode("中文错误".encode("gbk")), "中文错误")

    def test_session_and_large_highlight(self) -> None:
        sessions = [{"sessionId": "home", "path": None}, {"sessionId": "project", "path": "demo"}]
        with patch.object(cli, "list_sessions", return_value=sessions):
            self.assertEqual(cli._resolve_active_session(None), "project")
        items = [f"target_{i}" for i in range(800)]
        with patch("pinbridge_eda.eda_bridge.invoke", return_value={"crossProbed": True}) as send:
            result = highlight_targets("project", items, items, items, items)
            self.assertGreater(send.call_count, 1)
            for call in send.call_args_list:
                self.assertLessEqual(len(json.dumps(call.kwargs["args"], ensure_ascii=False)), 6000)
            self.assertEqual(result["total_targets"], 3200)
            self.assertEqual(result["applied_targets"], 3200)
            self.assertFalse(result["truncated"])

    def test_failed_highlight_keeps_diff_bundle(self) -> None:
        base = Path(__file__).resolve().parents[1] / "examples/03_revision_v1_v2"
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out, patch.object(
            cli, "list_sessions", side_effect=cli.LcedaBridgeError("offline")
        ):
            self.assertEqual(cli.main(["diff", str(base / "v1"), str(base / "v2"),
                                       "--highlight", "--json", "--out", tmp]), 0)
            result = json.loads(out.getvalue())
            self.assertTrue(result["has_semantic_changes"])
            self.assertEqual(result["live_highlight"], {"ok": False, "skipped": True, "error": "offline"})
            self.assertTrue((Path(tmp) / "board_pins.patch").is_file())

    @patch("pinbridge_eda.eda_bridge.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe"))
    @patch("pinbridge_eda.eda_bridge.run_cli_command")
    def test_list_sessions_and_get_env(self, mock_run, _mock_find) -> None:
        mock_run.side_effect = [
            {"ok": True, "json": {"ok": True, "value": [{"sessionId": "s1", "status": "alive"}]}},
            {"ok": True, "json": {"ok": True, "value": {"isClient": True, "version": "4.1.123"}}},
        ]
        sessions = list_sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["sessionId"], "s1")

        env = get_editor_environment("s1")
        self.assertTrue(env["isClient"])
        self.assertEqual(env["version"], "4.1.123")

        invoke_args = mock_run.call_args_list[1][0][1]
        self.assertIn("--ext-uuid", invoke_args)
        idx = invoke_args.index("--ext-uuid")
        self.assertEqual(invoke_args[idx + 1], "eda")

    @patch("pinbridge_eda.eda_bridge.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe"))
    @patch("pinbridge_eda.eda_bridge.run_cli_command")
    def test_highlight_targets_passes_json_args(self, mock_run, _mock_find) -> None:
        mock_run.return_value = {"ok": True, "json": {"ok": True, "value": {"crossProbed": True, "selected": False}}}
        res = highlight_targets("s1", components=["U1"], pins=["U1_1"], nets=["LED_PIN"])
        self.assertTrue(res["crossProbed"])

        cmd_args = mock_run.call_args[0][1]
        args_idx = cmd_args.index("--args")
        payload = json.loads(cmd_args[args_idx + 1])
        self.assertEqual(payload["components"], ["U1"])
        self.assertEqual(payload["pins"], ["U1_1"])
        self.assertEqual(payload["nets"], ["LED_PIN"])

    @patch("pinbridge_eda.eda_bridge.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe"))
    @patch("pinbridge_eda.eda_bridge.run_cli_command")
    def test_invoke_error_raises_bridge_error(self, mock_run, _mock_find) -> None:
        mock_run.return_value = {"ok": False, "json": {"ok": False, "error": "SESSION_NOT_FOUND"}}
        with self.assertRaises(LcedaBridgeError):
            invoke("bad-id", "return 1;")


    @patch("pinbridge_eda.eda_bridge.time.sleep", return_value=None)
    @patch("pinbridge_eda.eda_bridge.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe"))
    @patch("pinbridge_eda.eda_bridge.run_cli_command")
    def test_ensure_schematic_open_polls_until_ready(self, mock_run, _mock_find, _mock_sleep) -> None:
        mock_run.side_effect = [
            {"ok": True, "json": {"ok": True, "value": {"readyState": "notLoaded", "alreadyOpen": False, "opened": False, "pageCount": 0}}},
            {"ok": True, "json": {"ok": True, "value": {"readyState": "ready", "alreadyOpen": False, "opened": True, "docReady": True, "pageName": "P1", "pageCount": 1}}},
        ]
        res = ensure_schematic_open("s1", wait_timeout_sec=5.0)
        self.assertTrue(res["opened"])
        self.assertTrue(res["docReady"])
        self.assertEqual(mock_run.call_count, 2)

    @patch("pinbridge_eda.eda_bridge.time.sleep", return_value=None)
    @patch("pinbridge_eda.eda_bridge.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe"))
    @patch("pinbridge_eda.eda_bridge.run_cli_command")
    def test_ensure_schematic_open_waits_past_ready_zero_pages(self, mock_run, _mock_find, _mock_sleep) -> None:
        ready_empty = {
            "ok": True,
            "json": {"ok": True, "value": {"readyState": "ready", "alreadyOpen": False, "opened": False, "pageCount": 0}},
        }
        ready_loaded = {
            "ok": True,
            "json": {"ok": True, "value": {"readyState": "ready", "alreadyOpen": False, "opened": True, "docReady": True, "pageName": "P1", "pageCount": 1}},
        }
        mock_run.side_effect = [ready_empty, ready_empty, ready_empty, ready_loaded]
        res = ensure_schematic_open("s1", wait_timeout_sec=50.0)
        self.assertTrue(res["opened"])
        self.assertEqual(res["pageCount"], 1)
        self.assertEqual(mock_run.call_count, 4)

    def test_has_client_project_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lite = Path(tmp) / "Lite.eprj3"
            lite.write_text('{"name":"Lite","format":"folder","version":"4.1"}', encoding="utf-8")
            self.assertFalse(has_client_project_profile(lite))

            full = Path(tmp) / "Full.eprj3"
            full.write_text('{"name":"Full","profile":{"schematics":{"s1":{}},"sheets":{"p1":{}}}}', encoding="utf-8")
            self.assertTrue(has_client_project_profile(full))

    def test_resolve_project_file_and_find_matching_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "MyBoard"
            pdir.mkdir(parents=True, exist_ok=True)
            eprj = pdir / "MyBoard.eprj3"
            eprj.write_text('{"name":"MyBoard"}', encoding="utf-8")

            other_dir = Path(tmp) / "OtherBoard"
            other_dir.mkdir(parents=True, exist_ok=True)
            other_eprj = other_dir / "Other.eprj3"
            other_eprj.write_text('{"name":"Other"}', encoding="utf-8")

            resolved = resolve_project_file(pdir)
            self.assertEqual(resolved, eprj.resolve())

            sessions = [
                {"sessionId": "home", "status": "alive", "path": None},
                {"sessionId": "other", "status": "alive", "path": str(other_eprj)},
                {"sessionId": "target", "status": "alive", "path": str(eprj)},
            ]
            # 无 project_path 时也应跳过 path=None 的主页面会话
            first_proj = find_matching_session(sessions, None)
            self.assertIsNotNone(first_proj)
            self.assertEqual(first_proj["sessionId"], "other")

            # 指定 project_path 时必须精确匹配对应工程
            matched = find_matching_session(sessions, pdir)
            self.assertIsNotNone(matched)
            self.assertEqual(matched["sessionId"], "target")

            # 仅有主页面时返回 None
            self.assertIsNone(find_matching_session([{"sessionId": "home", "status": "alive", "path": None}], pdir))

            empty_dir = Path(tmp) / "EmptyDir"
            empty_dir.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(LcedaBridgeError):
                resolve_project_file(empty_dir)


if __name__ == "__main__":
    unittest.main()
