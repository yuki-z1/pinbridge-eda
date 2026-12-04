"""针对 eda_bridge 会话管理、invoke 参数拼装与高亮逻辑的单元测试。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.eda_bridge import (
    LcedaBridgeError,
    ensure_schematic_open,
    get_editor_environment,
    highlight_targets,
    invoke,
    list_sessions,
)


class TestEdaBridge(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
